"""Per-group modular frontend, bottom-up DAG analysis with early cutoff, and scoped incremental lowering (M2).

Mirrors `src/compiler/btrc/pipeline/ModularAnalysis.btrc` with identical flat-text wire format
(`btrc-modgrp-v5` / `btrc-modgen-v13`) and identical cache keys so `btrcpy` and `btrcc` share
modular analysis and unit caches seamlessly.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from contextlib import closing
from dataclasses import dataclass, field, fields, is_dataclass, replace
from typing import Any

from ..abi.hosted import HOSTED_ABI
from ..analyzer.exports import ExportAnalyzer
from ..analyzer.ownership import OwnershipAnalyzer
from ..analyzer.program import STRING_CONSTANT_NODES, AnalyzedProgram
from ..analyzer.reachability import PrebuiltPackageSource, PrebuiltStdlibSource, StdlibReachability
from ..analyzer.types import TypeIdentity, TypeSystem
from ..backend.c_emitter import CEmitter
from ..frontend.imports import (
    FrontendVisibilityError,
    GroupedOwners,
    ImportVisibilityChecker,
    PackageQualifiedTypes,
)
from ..frontend.native.models import NativeGeneratedSource, NativeHeaderSource
from ..frontend.packages import NativeGeneratedUnit, NativeLinkPlan
from ..frontend.sources import (
    CompilerStdlibSource,
    PreprocessorConditionalError,
    ResolvedSource,
    SourceMap,
)
from ..frontend.stage import FrontendStage
from ..ir.lowering.ownership import CycleMetadata, ManagedValueSemantics
from ..ir.lowering.session import MethodShardPlan, ModuleLoweringFacts, ProgramLoweringFacts
from ..ir.lowering.types import CodegenError, CTypeLowerer
from ..ir.nodes import IRInclude, IRMacroDef, IRMacroUndef, IRModule
from ..ir.optimization.exceptions.effects import ErrorClause, ErrorEffectAnalysis, ErrorEffectSolution
from ..ir.optimization.optimizer import IROptimizer
from ..lexer.lexer import Lexer, LexerError
from ..parser.parser import ParseError, Parser
from ..runtime.catalog import RuntimeHelperCatalog
from ..syntax.ast import generated as ast
from ..syntax.ast.codec import AstCanonicalRenderer
from ..syntax.ast.generated import (
    AnnotationDecl,
    ClassDecl,
    EnumDecl,
    FunctionDecl,
    InterfaceDecl,
    MethodDecl,
    PreprocessorDirective,
    Program,
    PropertyDecl,
    RichEnumDecl,
    StructDecl,
    TypedefDecl,
    TypeExpr,
)
from ..syntax.ast.interface_file import InterfaceFile, InterfaceIndex
from ..syntax.ast.summary_file import CallableSummary, SummaryFile
from .modules import (
    RUNTIME_UNIT_NAME,
    CachedModuleArtifacts,
    DisabledModuleUnitStore,
    ForkedModuleUnitWorkers,
    ForkedVerificationChecks,
    GroupLineNumbers,
    ModularGenUnitRow,
    ModularHeaderIndex,
    ModuleGroupClosures,
    ModuleShardWork,
    ModuleSourceInputs,
    ModuleUnitBuild,
    ModuleUnitCompiler,
    ModuleUnitGraph,
    ModuleUnitRecord,
    ModuleUnitStore,
    ProgramInterface,
)
from .results import CompilerDiagnostic, CompilerFailure, CompilerOptions, CompilerOutput, CompilerResult
from .summaries import GroupSummaries


class ModularTextWriter:
    """Fast UTF-8 byte-length-prefixed flat-text encoder matching ModularAnalysis.btrc."""

    @staticmethod
    def sha256_text(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()

    @staticmethod
    def sha256_bytes(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def write_int(self, value: int) -> None:
        self._parts.append(f"{value}\n".encode("ascii"))

    def write_bool(self, value: bool) -> None:
        self._parts.append(b"1\n" if value else b"0\n")

    def write_str(self, value: str) -> None:
        raw = value.encode("utf-8", errors="surrogatepass")
        self._parts.append(f"{len(raw)}:".encode("ascii"))
        self._parts.append(raw)
        self._parts.append(b"\n")

    def write_strings(self, values: Sequence[str]) -> None:
        self.write_int(len(values))
        for item in values:
            self.write_str(item)

    def append_rows(self, data: bytes, offsets: list[int], first: int, end: int) -> None:
        """Append a contiguous run of complete, previously decoded rows."""
        self._parts.append(data[offsets[first] : offsets[end]])

    def finish(self) -> str:
        return b"".join(self._parts).decode("utf-8", errors="surrogatepass")


class ModularTextReader:
    """Fast UTF-8 byte-length-prefixed flat-text decoder matching ModularTextWriter."""

    def __init__(self, text: str) -> None:
        self._data = text.encode("utf-8", errors="surrogatepass")
        self._pos = 0
        self.ok = True
        self.canonical = True

    def at_end(self) -> bool:
        return self.ok and self._pos == len(self._data)

    def read_int(self) -> int:
        if not self.ok or self._pos >= len(self._data):
            self.ok = False
            return 0
        nl = self._data.find(b"\n", self._pos)
        if nl < 0:
            self.ok = False
            return 0
        raw = self._data[self._pos : nl]
        self._pos = nl + 1
        try:
            return self._decimal(raw)
        except ValueError:
            self.ok = False
            return 0

    def _decimal(self, raw: bytes) -> int:
        # Keep the reader's existing acceptance rules. Only replay the narrow
        # decimal spelling the writer would produce in both compilers.
        if len(raw) > 9 or not raw.isdigit() or (len(raw) > 1 and raw[0] == 48):
            self.canonical = False
        return int(raw.decode("ascii"))

    def read_bool(self) -> bool:
        if not self.ok or self._pos + 2 > len(self._data) or self._data[self._pos + 1] != 10:
            self.ok = False
            return False
        ch = self._data[self._pos]
        if ch not in (48, 49):
            self.ok = False
            return False
        self._pos += 2
        return ch == 49

    def read_str(self) -> str:
        if not self.ok or self._pos >= len(self._data):
            self.ok = False
            return ""
        colon = self._data.find(b":", self._pos)
        if colon < 0:
            self.ok = False
            return ""
        try:
            length = self._decimal(self._data[self._pos : colon])
        except ValueError:
            self.ok = False
            return ""
        start = colon + 1
        end = start + length
        if length < 0 or end >= len(self._data) or self._data[end] != 10:
            self.ok = False
            return ""
        self._pos = end + 1
        return self._data[start:end].decode("utf-8", errors="surrogatepass") if length else ""

    def read_strings(self) -> list[str]:
        count = self.read_int()
        if not self.ok or count < 0:
            self.ok = False
            return []
        result = []
        for _ in range(count):
            result.append(self.read_str())
            if not self.ok:
                return []
        return result


@dataclass
class ModularCachedWarning:
    """One warning captured from an analyzed group with file-relative coordinates."""

    message: str
    file: str
    line: int
    col: int
    text: str
    has_source: bool


@dataclass
class ModularGroupRecord:
    """Persisted per-group analysis record (M2) enabling cache reuse and early cutoff."""

    RECORD_KIND = "group-analysis-v3"
    BTRI_KIND = "group-interface-v3"
    BTRS_KIND = "group-summary-v2"

    group: str = ""
    source_digest: str = ""
    native_digest: str = ""
    interface_content_hash: str = ""
    header_hash: str = ""
    btri_digest: str = ""
    btrs_digest: str = ""
    needs_foreign_bodies: bool = False
    has_realtime_safe: bool = False
    has_main_entry: bool = False
    has_pruned_bodies: bool = False
    weak_targets: list[str] = field(default_factory=list)
    exports: list[str] = field(default_factory=list)
    preproc_files: list[str] = field(default_factory=list)
    preproc_texts: list[str] = field(default_factory=list)
    symbol_names: list[str] = field(default_factory=list)
    symbol_files: list[str] = field(default_factory=list)
    type_names: list[str] = field(default_factory=list)
    type_files: list[str] = field(default_factory=list)
    qualifiable_names: list[str] = field(default_factory=list)
    qualifiable_files: list[str] = field(default_factory=list)
    warnings: list[ModularCachedWarning] = field(default_factory=list)
    entry_shape: str = ""
    entry_hashes: list[str] = field(default_factory=list)
    method_names: list[str] = field(default_factory=list)
    method_hashes: list[str] = field(default_factory=list)
    used_entries: list[str] = field(default_factory=list)
    exposed_entries: list[str] = field(default_factory=list)

    def layout_names(self) -> set[str]:
        # Of the indexed types, only classes appear in the qualified inventory.
        return set(self.type_names).difference(self.qualifiable_names) if self.entry_shape else set()

    def write_to(self, w: ModularTextWriter) -> None:
        w.write_str(self.group)
        w.write_str(self.source_digest)
        w.write_str(self.native_digest)
        w.write_str(self.interface_content_hash)
        w.write_str(self.header_hash)
        w.write_str(self.btri_digest)
        w.write_str(self.btrs_digest)
        w.write_bool(self.needs_foreign_bodies)
        w.write_bool(self.has_realtime_safe)
        w.write_bool(self.has_main_entry)
        w.write_bool(self.has_pruned_bodies)
        w.write_strings(self.weak_targets)
        w.write_strings(self.exports)
        w.write_strings(self.preproc_files)
        w.write_strings(self.preproc_texts)
        w.write_strings(self.symbol_names)
        w.write_strings(self.symbol_files)
        w.write_strings(self.type_names)
        w.write_strings(self.type_files)
        w.write_strings(self.qualifiable_names)
        w.write_strings(self.qualifiable_files)
        w.write_str(self.entry_shape)
        w.write_strings(self.entry_hashes)
        if self.entry_shape:
            w.write_strings(self.method_names)
            w.write_strings(self.method_hashes)
        w.write_strings(self.used_entries)
        w.write_strings(self.exposed_entries)
        w.write_int(len(self.warnings))
        for warn in self.warnings:
            w.write_str(warn.message)
            w.write_str(warn.file)
            w.write_int(warn.line)
            w.write_int(warn.col)
            w.write_str(warn.text)
            w.write_bool(warn.has_source)

    @classmethod
    def read_from(cls, r: ModularTextReader) -> ModularGroupRecord | None:
        rec = cls()
        rec.group = r.read_str()
        rec.source_digest = r.read_str()
        rec.native_digest = r.read_str()
        rec.interface_content_hash = r.read_str()
        rec.header_hash = r.read_str()
        rec.btri_digest = r.read_str()
        rec.btrs_digest = r.read_str()
        rec.needs_foreign_bodies = r.read_bool()
        rec.has_realtime_safe = r.read_bool()
        rec.has_main_entry = r.read_bool()
        rec.has_pruned_bodies = r.read_bool()
        rec.weak_targets = r.read_strings()
        rec.exports = r.read_strings()
        rec.preproc_files = r.read_strings()
        rec.preproc_texts = r.read_strings()
        rec.symbol_names = r.read_strings()
        rec.symbol_files = r.read_strings()
        rec.type_names = r.read_strings()
        rec.type_files = r.read_strings()
        rec.qualifiable_names = r.read_strings()
        rec.qualifiable_files = r.read_strings()
        rec.entry_shape = r.read_str()
        rec.entry_hashes = r.read_strings()
        if rec.entry_shape:
            rec.method_names = r.read_strings()
            rec.method_hashes = r.read_strings()
        rec.used_entries = r.read_strings()
        rec.exposed_entries = r.read_strings()
        if (
            not r.ok
            or len(rec.preproc_files) != len(rec.preproc_texts)
            or len(rec.symbol_names) != len(rec.symbol_files)
            or len(rec.type_names) != len(rec.type_files)
            or len(rec.qualifiable_names) != len(rec.qualifiable_files)
            or bool(rec.entry_shape) != bool(rec.entry_hashes)
            or (rec.entry_shape and (len(rec.entry_shape) != 64 or len(rec.entry_hashes) != len(rec.symbol_names)))
            or any(len(digest) != 64 for digest in rec.entry_hashes)
            or len(rec.method_names) != len(rec.method_hashes)
            or any(len(digest) != 64 for digest in rec.method_hashes)
            or len(set(rec.method_names)) != len(rec.method_names)
            or any(
                label.count(".") != 1
                or label.startswith(".")
                or label.endswith(".")
                or label.partition(".")[0] not in rec.symbol_names
                for label in rec.method_names
            )
        ):
            return None
        wn = r.read_int()
        if not r.ok or wn < 0:
            return None
        for _ in range(wn):
            m = r.read_str()
            f = r.read_str()
            line = r.read_int()
            col = r.read_int()
            t = r.read_str()
            has_src = r.read_bool()
            if not r.ok:
                return None
            rec.warnings.append(ModularCachedWarning(m, f, line, col, t, has_src))
        return rec if r.ok else None

    def to_text(self) -> str:
        w = ModularTextWriter()
        w.write_str("btrc-modgrp-v5")
        self.write_to(w)
        return w.finish()

    @classmethod
    def from_text(cls, text: str) -> ModularGroupRecord | None:
        r = ModularTextReader(text)
        if r.read_str() != "btrc-modgrp-v5" or not r.ok:
            return None
        rec = cls.read_from(r)
        return rec if rec is not None and r.at_end() else None


@dataclass
class ModularGenGroupRow:
    group: str
    source_digest: str
    native_digest: str
    analysis_key: str
    btri_digest: str
    btrs_digest: str
    interface_content_hash: str
    header_hash: str
    shards: int
    package_syntax: bool = False
    source_receipt: str = ""


@dataclass
class ModularGenNativeUnitRow:
    name: str
    language: str
    std: str
    mode: str
    key: str
    digest: str


@dataclass
class _GenerationRows:
    """Byte offsets in a fully decoded generation, only for replace-only updates."""

    data: bytes
    groups: list[int] = field(default_factory=list)
    records: list[int] = field(default_factory=list)
    units: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class ModularPackageOwner:
    """Checked package inputs for a scoped edit. Live suppliers carry only their receipt."""

    receipt: str
    # Only direct types have a "struct T" entry. "struct T.field=U"
    # records a reachable field without importing U into this scope.
    available: tuple[str, ...] = ()
    mentions: tuple[str, ...] = ()


@dataclass
class ModularGenerationRecord:
    """Compact whole-program generation snapshot for M2 modular analysis and scoped incremental lowering."""

    RECORD_KIND = "modular-generation-v2"
    # Earlier generations may point at a specialization from a different owner.
    LATEST_KIND = "modular-latest-v3"
    BLOB_KIND = "modular-text-blob-v1"

    @staticmethod
    def _encode_preproc(w: ModularTextWriter, decls: Sequence[object]) -> None:
        w.write_int(len(decls))
        for decl in decls:
            if isinstance(decl, IRInclude):
                w.write_int(1)
                w.write_bool(decl.is_system)
                w.write_str(decl.header)
                w.write_str("")
                w.write_bool(False)
                w.write_strings(())
                w.write_str("")
            elif isinstance(decl, IRMacroDef):
                w.write_int(2)
                w.write_bool(True)
                w.write_str("")
                w.write_str(decl.name)
                w.write_bool(decl.params is not None)
                w.write_strings(decl.params or ())
                w.write_str(decl.replacement)
            elif isinstance(decl, IRMacroUndef):
                w.write_int(3)
                w.write_bool(True)
                w.write_str("")
                w.write_str(decl.name)
                w.write_bool(False)
                w.write_strings(())
                w.write_str("")
            else:
                raise ValueError(f"unsupported preprocessor decl: {type(decl).__name__}")

    @staticmethod
    def _decode_preproc(r: ModularTextReader) -> list[object] | None:
        count = r.read_int()
        if not r.ok or count < 0:
            return None
        out: list[object] = []
        for _ in range(count):
            kind = r.read_int()
            is_system = r.read_bool()
            header = r.read_str()
            name = r.read_str()
            function_like = r.read_bool()
            params = r.read_strings()
            replacement = r.read_str()
            if not r.ok:
                return None
            if kind == 1:
                out.append(IRInclude(header=header, is_system=is_system))
            elif kind == 2:
                out.append(
                    IRMacroDef(name=name, params=list(params) if function_like else None, replacement=replacement)
                )
            elif kind == 3:
                out.append(IRMacroUndef(name=name))
            else:
                return None
        return out

    context: str = ""
    stdlib_source_digest: str = ""
    native_identity: str = ""
    qualified_names: str = ""
    primary_key: str = ""
    primary_digest: str = ""
    runtime_key: str = ""
    runtime_digest: str = ""
    program_releases_cyclable: bool = False
    releases_cyclable_count: int = 0
    group_order: list[str] = field(default_factory=list)
    group_rows: list[ModularGenGroupRow] = field(default_factory=list)
    group_records: list[ModularGroupRecord] = field(default_factory=list)
    unit_rows: list[ModularGenUnitRow] = field(default_factory=list)
    program_preprocessor: list[object] = field(default_factory=list)
    program_unit_preprocessor: list[object] = field(default_factory=list)
    program_error_atoms: list[str] = field(default_factory=list)
    program_owned_entries: dict[str, list[str]] = field(default_factory=dict)
    program_weak_targets: list[str] = field(default_factory=list)
    program_generic_instances: list[str] = field(default_factory=list)
    type_argument_groups: dict[str, dict[str, str]] = field(default_factory=dict)
    program_kept_instances: list[str] = field(default_factory=list)
    program_helper_counts: dict[str, int] = field(default_factory=dict)
    program_unreached_stdlib: list[str] = field(default_factory=list)
    program_cyclable_runtime_types: list[str] = field(default_factory=list)
    program_visitor_types: list[str] = field(default_factory=list)
    program_retained_helpers: list[str] = field(default_factory=list)
    program_generated_units: list[ModularGenNativeUnitRow] = field(default_factory=list)
    program_exports: list[str] = field(default_factory=list)
    program_module_roots: list[str] = field(default_factory=list)
    program_native_headers: dict[str, list[str]] = field(default_factory=dict)
    program_lexical_type_names: list[str] = field(default_factory=list)
    file_order_digest: str = ""
    program_declaration_table: str = ""
    runtime_header_key: str = ""
    runtime_header_digest: str = ""
    program_header_key: str = ""
    program_header_digest: str = ""
    program_header_symbols: list[str] = field(default_factory=list)
    program_header_structs: list[str] = field(default_factory=list)
    package_headers: dict[str, list[str]] = field(default_factory=dict)
    group_packages: dict[str, str] = field(default_factory=dict)
    package_owners: dict[str, ModularPackageOwner] = field(default_factory=dict)
    shard_flags: tuple[str, ...] = ()
    cycle_rows: dict[str, tuple[str, ...]] = field(default_factory=dict)
    native_rows: dict[str, tuple[str, ...]] = field(default_factory=dict)
    reach_rows: dict[str, tuple[str, ...]] = field(default_factory=dict)
    interface_digests: dict[str, str] = field(default_factory=dict)
    native_digests: dict[str, str] = field(default_factory=dict)
    unowned_natives_digest: str = ""
    others_digest: str = ""

    _previous: _GenerationRows | None = field(default=None, init=False, repr=False, compare=False)

    def to_text(self) -> str:
        return self._encode(self.group_rows, self.group_records, self.unit_rows, None)

    def next_text(
        self, groups: list[ModularGenGroupRow], records: list[ModularGroupRecord], units: list[ModularGenUnitRow]
    ) -> str:
        """Serialize a scoped update. Keep prior rows immutable and replace every edited row."""
        return self._encode(groups, records, units, self._previous)

    def _encode(
        self,
        groups: list[ModularGenGroupRow],
        records: list[ModularGroupRecord],
        units: list[ModularGenUnitRow],
        previous: _GenerationRows | None,
    ) -> str:
        w = ModularTextWriter()

        def changed[Row](current: list[Row], prior: list[Row], offsets: list[int]) -> Iterator[Row]:
            # Scoped lowering never mutates prior rows. Every edit and
            # reversion replaces the row, so only same-slot objects splice.
            w.write_int(len(current))
            if previous is None or current is prior or len(current) != len(prior) or len(offsets) != len(current) + 1:
                yield from current
                return
            i = 0
            while i < len(current):
                start = i
                while i < len(current) and current[i] is prior[i]:
                    i += 1
                if i > start:
                    w.append_rows(previous.data, offsets, start, i)
                else:
                    yield current[i]
                    i += 1

        w.write_str("btrc-modgen-v13")
        w.write_str(self.context)
        w.write_str(self.stdlib_source_digest)
        w.write_str(self.native_identity)
        w.write_str(self.qualified_names)
        w.write_str(self.primary_key)
        w.write_str(self.primary_digest)
        w.write_str(self.runtime_key)
        w.write_str(self.runtime_digest)
        w.write_bool(self.program_releases_cyclable)
        w.write_int(self.releases_cyclable_count)
        w.write_strings(self.group_order)
        for row in changed(groups, self.group_rows, previous.groups if previous else []):
            w.write_str(row.group)
            w.write_str(row.source_digest)
            w.write_str(row.native_digest)
            w.write_str(row.analysis_key)
            w.write_str(row.btri_digest)
            w.write_str(row.btrs_digest)
            w.write_str(row.interface_content_hash)
            w.write_str(row.header_hash)
            w.write_int(row.shards)
            w.write_bool(row.package_syntax)
            w.write_str(row.source_receipt)
        for grec in changed(records, self.group_records, previous.records if previous else []):
            grec.write_to(w)
        for row in changed(units, self.unit_rows, previous.units if previous else []):
            w.write_str(row.state_name)
            w.write_str(row.base_group)
            w.write_str(row.unit_name)
            w.write_str(row.unit_key)
            w.write_str(row.text_digest)
            w.write_bool(row.kept)
            w.write_str(row.scoped_program_identity)
            w.write_str(row.shard_program_digest)
            w.write_bool(row.has_raise)
            w.write_str(row.clauses_digest)
            w.write_bool(row.releases_cyclable)
            w.write_bool(row.defines_entry)
            w.write_str(row.realtime_digest)
            w.write_strings(row.instance_refs)
            w.write_strings(row.helpers)
            w.write_strings(row.module_roots)
            w.write_strings(row.consulted_sources)
            w.write_int(len(row.headers))
            for hname, hdigest, hkey, hpure in row.headers:
                w.write_str(hname)
                w.write_str(hdigest)
                w.write_str(hkey)
                w.write_bool(hpure)
            w.write_strings(row.pkg_headers)
            w.write_bool(row.uses_program_header)
        self._encode_preproc(w, self.program_preprocessor)
        self._encode_preproc(w, self.program_unit_preprocessor)
        w.write_strings(self.program_error_atoms)
        okeys = sorted(self.program_owned_entries)
        w.write_int(len(okeys))
        for k in okeys:
            w.write_str(k)
            w.write_strings(self.program_owned_entries[k])
        w.write_strings(self.program_weak_targets)
        w.write_strings(self.program_generic_instances)
        w.write_int(len(self.type_argument_groups))
        for owner, arguments in sorted(self.type_argument_groups.items()):
            w.write_str(owner)
            w.write_int(len(arguments))
            for name, digest in sorted(arguments.items()):
                w.write_str(name)
                w.write_str(digest)
        w.write_strings(self.program_kept_instances)
        hkeys = sorted(self.program_helper_counts)
        w.write_int(len(hkeys))
        for k in hkeys:
            w.write_str(k)
            w.write_int(self.program_helper_counts[k])
        w.write_strings(self.program_unreached_stdlib)
        w.write_strings(self.program_cyclable_runtime_types)
        w.write_strings(self.program_visitor_types)
        w.write_strings(self.program_retained_helpers)
        w.write_int(len(self.program_generated_units))
        for g in self.program_generated_units:
            w.write_str(g.name)
            w.write_str(g.language)
            w.write_str(g.std)
            w.write_str(g.mode)
            w.write_str(g.key)
            w.write_str(g.digest)
        w.write_strings(self.program_exports)
        w.write_strings(self.program_module_roots)
        nhkeys = sorted(self.program_native_headers)
        w.write_int(len(nhkeys))
        for k in nhkeys:
            w.write_str(k)
            w.write_strings(self.program_native_headers[k])
        w.write_strings(self.program_lexical_type_names)
        w.write_str(self.file_order_digest)
        w.write_str(self.program_declaration_table)
        w.write_str(self.runtime_header_key)
        w.write_str(self.runtime_header_digest)
        w.write_str(self.program_header_key)
        w.write_str(self.program_header_digest)
        w.write_strings(self.program_header_symbols)
        w.write_strings(self.program_header_structs)
        phkeys = sorted(self.package_headers)
        w.write_int(len(phkeys))
        for k in phkeys:
            w.write_str(k)
            w.write_strings(self.package_headers[k])
        gpkeys = sorted(self.group_packages)
        w.write_int(len(gpkeys))
        for k in gpkeys:
            w.write_str(k)
            w.write_str(self.group_packages[k])
        w.write_int(len(self.package_owners))
        for group, owner in sorted(self.package_owners.items()):
            w.write_str(group)
            w.write_str(owner.receipt)
            w.write_strings(owner.available)
            w.write_strings(owner.mentions)
        w.write_strings(self.shard_flags)
        for rows in (self.cycle_rows, self.native_rows, self.reach_rows):
            w.write_int(len(rows))
            for group in sorted(rows):
                w.write_str(group)
                w.write_strings(rows[group])
        for digests in (self.interface_digests, self.native_digests):
            w.write_int(len(digests))
            for group in sorted(digests):
                w.write_str(group)
                w.write_str(digests[group])
        w.write_str(self.unowned_natives_digest)
        w.write_str(self.others_digest)
        return w.finish()

    @classmethod
    def from_text(cls, text: str, *, incremental: bool = False) -> ModularGenerationRecord | None:
        r = ModularTextReader(text)
        if r.read_str() != "btrc-modgen-v13" or not r.ok:
            return None
        rec = cls()
        rec.context = r.read_str()
        rec.stdlib_source_digest = r.read_str()
        rec.native_identity = r.read_str()
        rec.qualified_names = r.read_str()
        rec.primary_key = r.read_str()
        rec.primary_digest = r.read_str()
        rec.runtime_key = r.read_str()
        rec.runtime_digest = r.read_str()
        rec.program_releases_cyclable = r.read_bool()
        rec.releases_cyclable_count = r.read_int()
        rec.group_order = r.read_strings()
        spans = _GenerationRows(r._data) if incremental else None
        gn = r.read_int()
        if not r.ok or gn < 0:
            return None
        if spans is not None:
            spans.groups.append(r._pos)
        for _ in range(gn):
            row = ModularGenGroupRow(
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_int(),
                r.read_bool(),
                r.read_str(),
            )
            if not r.ok:
                return None
            rec.group_rows.append(row)
            if spans is not None:
                spans.groups.append(r._pos)
        rn = r.read_int()
        if not r.ok or rn < 0:
            return None
        if spans is not None:
            spans.records.append(r._pos)
        for _ in range(rn):
            grec = ModularGroupRecord.read_from(r)
            if grec is None:
                return None
            rec.group_records.append(grec)
            if spans is not None:
                spans.records.append(r._pos)
        un = r.read_int()
        if not r.ok or un < 0:
            return None
        if spans is not None:
            spans.units.append(r._pos)
        for _ in range(un):
            sn = r.read_str()
            bg = r.read_str()
            uname = r.read_str()
            uk = r.read_str()
            td = r.read_str()
            kept = r.read_bool()
            sp = r.read_str()
            shard_digest = r.read_str()
            hr = r.read_bool()
            cd = r.read_str()
            rc = r.read_bool()
            de = r.read_bool()
            rtd = r.read_str()
            irefs = tuple(r.read_strings())
            hlps = tuple(r.read_strings())
            module_roots = tuple(r.read_strings())
            csrcs = tuple(r.read_strings())
            hn = r.read_int()
            if not r.ok or hn < 0:
                return None
            hdrs: list[tuple[str, str, str, bool]] = []
            for _ in range(hn):
                hdrs.append((r.read_str(), r.read_str(), r.read_str(), r.read_bool()))
            pkghs = tuple(r.read_strings())
            uph = r.read_bool()
            if not r.ok:
                return None
            rec.unit_rows.append(
                ModularGenUnitRow(
                    state_name=sn,
                    base_group=bg,
                    unit_name=uname,
                    unit_key=uk,
                    text_digest=td,
                    kept=kept,
                    scoped_program_identity=sp,
                    shard_program_digest=shard_digest,
                    has_raise=hr,
                    clauses_digest=cd,
                    releases_cyclable=rc,
                    defines_entry=de,
                    realtime_digest=rtd,
                    instance_refs=irefs,
                    helpers=hlps,
                    module_roots=module_roots,
                    consulted_sources=csrcs,
                    headers=tuple(hdrs),
                    pkg_headers=pkghs,
                    uses_program_header=uph,
                )
            )
            if spans is not None:
                spans.units.append(r._pos)
        pp = cls._decode_preproc(r)
        if pp is None:
            return None
        rec.program_preprocessor = pp
        upp = cls._decode_preproc(r)
        if upp is None:
            return None
        rec.program_unit_preprocessor = upp
        rec.program_error_atoms = r.read_strings()
        on = r.read_int()
        if not r.ok or on < 0:
            return None
        for _ in range(on):
            k = r.read_str()
            vals = r.read_strings()
            if not r.ok:
                return None
            rec.program_owned_entries[k] = vals
        rec.program_weak_targets = r.read_strings()
        rec.program_generic_instances = r.read_strings()
        owners = r.read_int()
        if not r.ok or not 0 <= owners <= len(rec.group_rows):
            return None
        for _ in range(owners):
            owner, count = r.read_str(), r.read_int()
            if not r.ok or not owner or count <= 0 or owner in rec.type_argument_groups:
                return None
            arguments: dict[str, str] = {}
            for _ in range(count):
                name, digest = r.read_str(), r.read_str()
                if not r.ok or not name or len(digest) != 64 or name in arguments:
                    return None
                arguments[name] = digest
            rec.type_argument_groups[owner] = arguments
        rec.program_kept_instances = r.read_strings()
        hn = r.read_int()
        if not r.ok or hn < 0:
            return None
        for _ in range(hn):
            k = r.read_str()
            c = r.read_int()
            if not r.ok:
                return None
            rec.program_helper_counts[k] = c
        rec.program_unreached_stdlib = r.read_strings()
        rec.program_cyclable_runtime_types = r.read_strings()
        rec.program_visitor_types = r.read_strings()
        rec.program_retained_helpers = r.read_strings()
        gun = r.read_int()
        if not r.ok or gun < 0:
            return None
        for _ in range(gun):
            g = ModularGenNativeUnitRow(
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
                r.read_str(),
            )
            if not r.ok:
                return None
            rec.program_generated_units.append(g)
        rec.program_exports = r.read_strings()
        rec.program_module_roots = r.read_strings()
        nhn = r.read_int()
        if not r.ok or nhn < 0:
            return None
        for _ in range(nhn):
            k = r.read_str()
            vals = r.read_strings()
            if not r.ok:
                return None
            rec.program_native_headers[k] = vals
        rec.program_lexical_type_names = r.read_strings()
        rec.file_order_digest = r.read_str()
        rec.program_declaration_table = r.read_str()
        rec.runtime_header_key = r.read_str()
        rec.runtime_header_digest = r.read_str()
        rec.program_header_key = r.read_str()
        rec.program_header_digest = r.read_str()
        rec.program_header_symbols = r.read_strings()
        rec.program_header_structs = r.read_strings()
        phn = r.read_int()
        if not r.ok or phn < 0:
            return None
        for _ in range(phn):
            k = r.read_str()
            vals = r.read_strings()
            if not r.ok:
                return None
            rec.package_headers[k] = vals
        gpn = r.read_int()
        if not r.ok or gpn < 0:
            return None
        for _ in range(gpn):
            k = r.read_str()
            v = r.read_str()
            if not r.ok:
                return None
            rec.group_packages[k] = v
        count = r.read_int()
        if not r.ok or not 0 <= count <= len(rec.group_rows):
            return None
        for _ in range(count):
            group = r.read_str()
            owner = ModularPackageOwner(r.read_str(), tuple(r.read_strings()), tuple(r.read_strings()))
            if not r.ok or len(owner.receipt) != 64 or group in rec.package_owners:
                return None
            rec.package_owners[group] = owner
        rec.shard_flags = tuple(r.read_strings())
        for rows in (rec.cycle_rows, rec.native_rows, rec.reach_rows):
            count = r.read_int()
            if not r.ok or count < 0:
                return None
            for _ in range(count):
                group = r.read_str()
                values = tuple(r.read_strings())
                if not r.ok or group in rows:
                    return None
                rows[group] = values
        for digests in (rec.interface_digests, rec.native_digests):
            count = r.read_int()
            if not r.ok or count < 0:
                return None
            for _ in range(count):
                group = r.read_str()
                digest = r.read_str()
                if not r.ok or group in digests:
                    return None
                digests[group] = digest
        rec.unowned_natives_digest = r.read_str()
        rec.others_digest = r.read_str()
        if not r.at_end():
            return None
        if r.canonical:
            rec._previous = spans
        return rec


@dataclass
class ModularGroupReads:
    """Unbound names from one worker. Never persisted in a group record."""

    names: set[str] = field(default_factory=set)
    receivers: set[str] = field(default_factory=set)
    signatures: dict[int, list[str]] = field(default_factory=dict)

    @staticmethod
    def local_names(rec: ModularGroupRecord, declarations: Sequence[Any]) -> set[str]:
        if not rec.entry_shape or len(rec.symbol_names) < 2:
            return set()
        return {decl.name for decl in declarations if isinstance(decl, (ClassDecl, ast.VarDeclStmt))}

    @staticmethod
    def signature_reads(
        rec: ModularGroupRecord, declarations: Sequence[Any], possible_layouts: Set[str]
    ) -> dict[int, list[str]]:
        """Resolve references once per group. Slots address entry hashes followed by method hashes."""
        rows: dict[int, list[str]] = {}
        if not rec.entry_shape:
            return rows
        # A constructor mentions its class and every constant declares its
        # name. Track actual signature references alongside layout reads.
        siblings = ModularGroupReads.local_names(rec, declarations)
        if not (possible_layouts or siblings):
            return rows
        methods = {name: len(rec.entry_hashes) + i for i, name in enumerate(rec.method_names)}
        for index, decl in enumerate(declarations):
            if isinstance(decl, (StructDecl, ast.VarDeclStmt)):
                continue
            members = decl.members if isinstance(decl, ClassDecl) else (decl,)
            family: set[str] = set()
            for member in members:
                if isinstance(member, ast.FieldDecl):
                    # The owner binds storage separately. Every non-scalar
                    # field requires a layout, even if absent from this map.
                    continue
                names: set[str] = set()
                result = None if isinstance(member, MethodDecl) and member.is_constructor else member.return_type
                StdlibReachability.mentioned_names(
                    (result, member.params, member.requires_clauses, member.ensures_clauses), names
                )
                names = {name for name in names if name in possible_layouts or name in siblings}
                if not names:
                    continue
                family.update(names)
                if isinstance(decl, ClassDecl):
                    slot = methods.get(f"{decl.name}.{member.name}")
                    if slot is not None:
                        rows[slot] = sorted(names)
            if family:
                rows[index] = sorted(family)
        return rows

    @classmethod
    def collect(
        cls, rec: ModularGroupRecord, declarations: list[Any], scan: ModularGroupScan, possible_layouts: Set[str]
    ) -> ModularGroupReads:
        reads = cls()
        # A leaf with no local siblings has no entry candidates. A group with
        # preprocessor directives conservatively consumes every candidate.
        siblings = bool(rec.entry_shape) and (len(rec.symbol_names) > 1 or bool(rec.method_names))
        if not rec.preproc_texts and (siblings or scan.outgoing[rec.group]):
            StdlibReachability.mentioned_names(declarations, reads.names, deferred_receivers=reads.receivers)
        if siblings or rec.type_names or scan.outgoing[rec.group]:
            reads.signatures = cls.signature_reads(rec, declarations, possible_layouts)
        return reads


class ModularEntryIndex:
    """Index checked declarations once as their owners retire in dependency order."""

    def __init__(self) -> None:
        self._slots: dict[str, list[int]] = {}
        self._owners: list[tuple[str, int, bool, str]] = []
        self._rows: dict[str, tuple[ModularGroupRecord, bytes | None]] = {}
        self._layouts: set[str] = set()

    def scope(
        self, group: str, scan: ModularGroupScan, records: Mapping[str, ModularGroupRecord]
    ) -> ModularEntryIndex | None:
        """Index only retired suppliers needed by a missing key. Never mix two versions of an owner."""
        for owner in scan.reached[group]:
            if owner == group:
                continue
            record = records.get(owner)
            if record is None or record.group != owner:
                return None
            row = self._rows.get(owner)
            if row is None:
                self.add(record)
            elif row[0] is not record:
                return None
        return self

    def scoped_reads(
        self, record: ModularGroupRecord, declarations: list[Any], scan: ModularGroupScan
    ) -> ModularGroupReads:
        # A local record can appear in a signature before it enters the
        # supplier index. The actual binding still requires a visible owner.
        self._layouts.update(record.layout_names())
        return ModularGroupReads.collect(record, declarations, scan, self._layouts)

    def add(self, record: ModularGroupRecord) -> None:
        self._rows[record.group] = record, None
        if not record.entry_shape:
            return
        layouts = record.layout_names()
        self._layouts.update(layouts)
        # Slots are contiguous within an owner, in the exact v3 key order.
        first = len(self._owners)
        symbol = (record.group, first, False, "")
        method = (record.group, first, True, "")
        for name, digest in zip(record.symbol_names, record.entry_hashes, strict=True):
            self._slots.setdefault(name, []).append(len(self._owners))
            self._owners.append((record.group, first, False, digest) if name in layouts else symbol)
        for name in record.method_names:
            self._slots.setdefault(name, []).append(len(self._owners))
            self._owners.append(method)

    def prepare_keys(self) -> None:
        """Freeze the common dependency bytes for a batch of keys after binding all declarations."""
        for group, (rec, _) in self._rows.items():
            self._rows[group] = rec, self._empty_row(rec)

    @staticmethod
    def _empty_row(rec: ModularGroupRecord) -> bytes:
        if rec.entry_shape:
            count = len(rec.entry_hashes) + len(rec.method_hashes)
            # A v3 key keeps the original ordinal of every unread declaration.
            row = ModularCompiler._fact_row((rec.group, rec.entry_shape)) + "0:" * count
            row += ModularCompiler._fact_row((rec.native_digest,))
        else:
            row = ModularCompiler._fact_row((rec.group, rec.interface_content_hash, rec.btrs_digest, rec.native_digest))
        return row.encode("utf-8", errors="surrogatepass")

    def read_slots(self, used: set[str], reached: frozenset[str]) -> dict[str, list[int]]:
        # Keep every visible candidate of an overload or ambiguous name.
        selected: dict[str, list[int]] = {}
        for name in used:
            for slot in self._slots.get(name, ()):
                group, first, _, _ = self._owners[slot]
                if group in reached:
                    selected.setdefault(group, []).append(slot - first)
        return selected

    def append_row(self, digest, rec: ModularGroupRecord, selected: Mapping[str, list[int]]) -> bool:
        row = self._rows.get(rec.group)
        if not row or row[0] is not rec:
            return False
        slots = selected.get(rec.group)
        if not slots:
            encoded = row[1]
            if encoded is None:
                encoded = self._empty_row(rec)
                self._rows[rec.group] = rec, encoded
            digest.update(encoded)
            return True
        if not rec.entry_shape:
            return False

        # The empty slots still participate in the key. Emit each gap as
        # one run, without inspecting the names or digests inside it.
        ModuleUnitCompiler._append_key_field(digest, rec.group)
        ModuleUnitCompiler._append_key_field(digest, rec.entry_shape)
        symbols = len(rec.entry_hashes)
        cursor = 0
        for slot in sorted(slots or ()):
            if cursor < slot:
                digest.update(b"0:" * (slot - cursor))
            value = rec.entry_hashes[slot] if slot < symbols else rec.method_hashes[slot - symbols]
            ModuleUnitCompiler._append_key_field(digest, value)
            cursor = slot + 1
        remaining = symbols + len(rec.method_hashes) - cursor
        if remaining:
            digest.update(b"0:" * remaining)
        ModuleUnitCompiler._append_key_field(digest, rec.native_digest)
        return True

    def project(
        self, rec: ModularGroupRecord, reads: ModularGroupReads, reached: frozenset[str], direct: Set[str]
    ) -> tuple[set[str], set[str], dict[str, str], set[str]]:
        # Names include tagged field types. Signatures may also mention a
        # layout in a default or contract. A direct receiver needs both
        # possible bindings until the method owner has been checked.
        names = reads.names.union(rec.symbol_names, reads.receivers)
        names.update(label.rpartition(".")[0] for label in reads.receivers)
        for signature in reads.signatures.values():
            names.update(signature)
        symbols: set[str] = set()
        methods: set[str] = set()
        layouts: dict[str, str] = {}
        storage: set[str] = set()
        for name in names:
            for slot in self._slots.get(name, ()):
                owner, _, method, layout = self._owners[slot]
                if owner not in reached:
                    continue
                (methods if method else symbols).add(name)
                if layout:
                    if owner in direct:
                        storage.add(name)
                    layouts[name] = "" if name in layouts else layout
        return symbols, methods, layouts, storage


@dataclass
class ModularPreparedInterface:
    header: str
    header_hash: str
    interface_content_hash: str
    btri: bytes
    btri_digest: str
    declaration_hashes: list[str]


@dataclass(frozen=True)
class ModularPreparedSummary:
    """One owner's verified summary, reused when publishing the generation."""

    btrs: bytes
    digest: str
    rows: list[CallableSummary]

    @classmethod
    def prepare(cls, declarations: Sequence[Any], analyzed: AnalyzedProgram) -> ModularPreparedSummary:
        rows = ModularCompiler.summaries_for_declarations(declarations, analyzed)
        data = SummaryFile.write(rows)
        return cls(data, ModularTextWriter.sha256_bytes(data), rows)


@dataclass(slots=True)
class ModularImportedEffects:
    """Project verified summaries once. Consumers merge only facts that cross the group boundary."""

    blocking: dict[str, str] = field(default_factory=dict)
    realtime: dict[str, tuple[str, str, tuple[str, ...]]] = field(default_factory=dict)
    diverges: set[str] = field(default_factory=set)
    borrow: dict[str, frozenset[int]] = field(default_factory=dict)

    def add(self, rows: Sequence[CallableSummary]) -> None:
        for row in rows:
            if row.blocking:
                self.blocking[row.label] = row.blocking
            if row.realtime_category:
                self.realtime[row.label] = (row.realtime_category, row.realtime_operation, tuple(row.realtime_path))
            if row.diverges:
                self.diverges.add(row.label)
            if row.borrow_only:
                self.borrow[row.label] = frozenset(row.borrow_only)

    def merge(self, provider: ModularImportedEffects) -> None:
        self.blocking.update(provider.blocking)
        self.realtime.update(provider.realtime)
        self.diverges.update(provider.diverges)
        self.borrow.update(provider.borrow)


@dataclass
class ModularAnalyzedGroup:
    group: str
    sub_program: Program
    analyzed: AnalyzedProgram
    own_declarations: list[Any]
    header: str
    record: ModularGroupRecord
    btri_bytes: bytes
    btrs_bytes: bytes
    analysis_key: str
    stable_type_arguments: bool = False


@dataclass
class ModularCompileAttempt:
    handled: bool = False
    result: CompilerResult | None = None
    analyzed_count: int = 0
    reused_count: int = 0
    early_cutoff_count: int = 0


@dataclass(frozen=True)
class _ModularShardEffects:
    """The owner solves effects without copying a worker's IR."""

    clauses: tuple[ErrorClause, ...]
    has_raise: bool
    mentions: frozenset[str]
    symbols: tuple[str, ...]
    digest: str


@dataclass
class _ModularStagedUnit:
    """The shared inputs of one stale shard, followed by its worker-local state."""

    state_name: str
    base_group: str
    shard_index: int
    shard_count: int
    error_group: str
    old_row: ModularGenUnitRow
    ag: ModularAnalyzedGroup
    facts: ProgramLoweringFacts
    header_index: ModularHeaderIndex
    group_own_hdr: str
    dep_hdrs: tuple[str, ...]
    effects: _ModularShardEffects = field(init=False)
    worker: int = -1
    unit: IRModule = field(init=False)
    err_analysis: ErrorEffectAnalysis = field(init=False)
    graph: ModuleUnitGraph = field(init=False)
    header_mod: IRModule | None = None
    header_provided: tuple[set[str], ...] | None = None
    header_exported: frozenset[str] = frozenset()
    header_pure: bool = False
    own_hdr: str = ""


@dataclass(frozen=True)
class _ModularFinishedUnit:
    """Independent shard output. Only the owner may publish it."""

    record: ModuleUnitRecord
    record_text: str
    header_text: str
    text_digest: str


@dataclass
class ModularSyntaxSnapshots:
    """Complete syntax for one resolved graph, distinct from body-elided semantic interfaces."""

    pending: dict[str, bytes] = field(default_factory=dict)
    verified: dict[str, InterfaceIndex] = field(default_factory=dict)
    bindings: set[str] = field(default_factory=set)
    binding_hits: int = 0

    def accepts(self, scan: ModularGroupScan, group: str) -> bool:
        return group not in scan.native_digests or group in self.bindings


class ModularVisibilityIndex:
    """Project nonlocal owners from the latest record for each group in the prior graph."""

    def __init__(self, prior: Mapping[str, ModularGroupRecord], current: Mapping[str, ModularGroupRecord]) -> None:
        self.symbols = GroupedOwners()
        self.types = GroupedOwners()
        for group, old in prior.items():
            record = current.get(group, old)
            self.symbols.replace(group, record.symbol_names, record.symbol_files)
            self.types.replace(group, record.type_names, record.type_files)

    def retire(self, group: str, old: ModularGroupRecord, record: ModularGroupRecord) -> None:
        if old.symbol_names != record.symbol_names or old.symbol_files != record.symbol_files:
            self.symbols.replace(group, record.symbol_names, record.symbol_files, old.symbol_names)
        if old.type_names != record.type_names or old.type_files != record.type_files:
            self.types.replace(group, record.type_names, record.type_files, old.type_names)


class ModularNativeIndex:
    """Select imported rows in resolver order, keeping adapter aliases visible only to import checks."""

    def __init__(self, source: ResolvedSource, scan: ModularGroupScan) -> None:
        self.declarations = source.native_declarations
        self.by_owner: dict[str, list[int]] = {}
        self.canonical: dict[str, list[int]] | None = None
        modules = {"": ""}
        for pos, decl in enumerate(self.declarations):
            origin = getattr(decl, "source_file", None)
            module = str(origin) if isinstance(origin, (NativeHeaderSource, NativeGeneratedSource)) else ""
            if module not in modules:
                modules[module] = scan.groups.group_of(source.graph.identity(module)) or ""
            self.by_owner.setdefault(modules[module], []).append(pos)

    def binding_functions(self, group: str, duplicates: set[str]) -> tuple[str, ...] | None:
        """Require a unique scalar C declaration, never an adapter or resource supplied by a sibling."""
        if group not in self.by_owner:
            return None
        names = []
        for pos in self.by_owner[group]:
            decl = self.declarations[pos]
            origin = getattr(decl, "source_file", None)
            if (
                not isinstance(origin, NativeHeaderSource)
                or origin.language != "c"
                or origin.coalesced
                or origin.invocation
                or not PrebuiltStdlib._scalar_prototype(decl)
                or decl.name in duplicates
                or origin.call_contract is None
                or origin.call_contract.adapter_symbol(decl.name) != decl.name
            ):
                return None
            names.append(decl.name)
        return tuple(names)

    def visible(self, reached: set[str]) -> list[int]:
        rows = list(self.by_owner.get("", ()))
        for owner in reached:
            if owner and owner in self.by_owner:
                rows.extend(self.by_owner[owner])
        rows.sort()
        return rows

    def semantic(self, visible: list[int], aliases: set[str]) -> list[int]:
        if not aliases:
            return visible
        # A sibling may own the canonical adapter. Do not expose other rows
        # from that sibling or treat a generated record as a header alias.
        if self.canonical is None:
            self.canonical = {}
            for pos, decl in enumerate(self.declarations):
                origin = getattr(decl, "source_file", None)
                if isinstance(origin, NativeHeaderSource) and not origin.coalesced:
                    name = decl.alias if isinstance(decl, TypedefDecl) else decl.name
                    self.canonical.setdefault(name, []).append(pos)
        selected = set()
        for pos in visible:
            origin = getattr(self.declarations[pos], "source_file", None)
            if not isinstance(origin, NativeHeaderSource) or not origin.coalesced:
                selected.add(pos)
        for name in aliases:
            selected.update(self.canonical.get(name, ()))
        return sorted(selected)


class ModularInterfaceReads:
    """Share verified BTRI indexes on the owner thread for one resolved line map."""

    def __init__(self, lines: GroupLineNumbers) -> None:
        self._lines = lines
        self._indexes: dict[tuple[str, str], InterfaceIndex] = {}
        self._remaining = ProgramInterface.MAX_SNAPSHOT_BYTES

    def read(
        self,
        store: ModuleUnitStore,
        group: str,
        digest: str,
        input_path: str | None,
        *,
        remember: bool = False,
    ) -> InterfaceIndex:
        # Only the immutable, content-addressed file crosses lookups. Every
        # owner must still prove its own receipt and decode fresh declarations.
        if len(digest) != 64:
            raise ValueError("invalid group file")
        key = group, digest
        if key in self._indexes:
            return self._indexes[key]
        data = ProgramInterface.load_binary(
            store, ModularGroupRecord.BTRI_KIND, "group:" + group, digest, ProgramInterface.MAX_SNAPSHOT_BYTES, input_path
        )
        index = InterfaceIndex(data, line_map=self._lines.merged(group))
        if remember and len(data) <= self._remaining and len(self._indexes) < ProgramInterface.MAX_SNAPSHOT_GROUPS:
            self._indexes[key] = index
            self._remaining -= len(data)
        return index

    def clear(self) -> None:
        self._indexes.clear()
        self._remaining = ProgramInterface.MAX_SNAPSHOT_BYTES


class ModularGroupScan:
    """Pre-parse scan of all compilation groups from resolved source lines and dependency edges."""

    @staticmethod
    def source_receipt(digest: str, runs: str) -> str:
        return ModularTextWriter.sha256_text("btrc-group-source-receipt-v1\n" + digest + runs)

    def __init__(
        self,
        source: ResolvedSource,
        jobs: int = 1,
        profile: dict[str, float] | None = None,
        prior: ModularGenerationRecord | None = None,
    ) -> None:
        self._source = source
        self.groups = source.graph.compilation_groups(source.root_source_path)
        # The SCC walk already emits dependencies before importers.
        self.topo_order = list(self.groups.names())
        self.group_of_file: dict[str, str] = {}
        self.file_identity_of: dict[str, str] = {}
        self.files_by_group: dict[str, list[str]] = {grp: [] for grp in self.groups.names()}
        self.native_digests: dict[str, str] = {}
        self.import_edge_digests: dict[str, str] = {}
        self.line_spans_by_group: dict[str, list[tuple[int, int]]] = {}
        self.stdlib_source_digest = ModularTextWriter.sha256_text(source.stdlib_source) if source.stdlib_source else ""

        user_lines = source.user_source.split("\n") if source.user_source else []
        stdlib_lines = source.stdlib_source.count("\n") + 1 if source.stdlib_source else 0
        self.stdlib_line_count = stdlib_lines
        self.user_lines = user_lines
        positions = source.source_positions
        # Declaration, warning and body-reader attribution all use the same
        # resolution. Counting the merged source for each declaration would
        # rescan every imported file.
        self.source_map = SourceMap(positions, len(user_lines) or 1, stdlib_lines, False)
        pos_offset = max(0, len(positions) - len(user_lines))

        file_order: list[str] = []
        line_count = len(positions) - pos_offset

        def record_run(src_file: str, start: int, end: int) -> None:
            if end <= pos_offset or (not src_file and start <= pos_offset):
                return
            if src_file not in self.file_identity_of:
                fid = source.graph.identity(src_file)
                grp = self.groups.group_of(fid)
                self.group_of_file[src_file] = grp
                self.group_of_file[fid] = grp
                self.file_identity_of[src_file] = fid
                if grp and fid not in self.files_by_group.setdefault(grp, []):
                    self.files_by_group[grp].append(fid)
            file_order.append(self.file_identity_of[src_file])
            owner = self.group_of_file[src_file]
            if owner:
                first = max(0, start - pos_offset)
                stop = len(user_lines) if end == len(positions) else end - pos_offset
                self.line_spans_by_group.setdefault(owner, []).append((first, stop))

        self.line_numbers = GroupLineNumbers(source, self.groups, on_run=record_run)
        self.interface_reads = ModularInterfaceReads(self.line_numbers)

        # The source key repeats the path, position and text framing for
        # every line. Its receipt encodes the same inputs once per consecutive
        # run, including resumed files, blank lines and jumps in native lines.
        previous = {row.group: row for row in prior.group_rows} if prior is not None else {}

        def source_rows(group: str, *, key: bool, receipt: bool) -> tuple[str, str]:
            exact = hashlib.sha256()
            runs = hashlib.sha256()
            prefix = b""
            for start, end in self.line_spans_by_group.get(group, ()):
                end = min(end, line_count)
                if start >= end:
                    continue
                path = self.file_identity_of[positions[pos_offset + start][0]]
                if key:
                    encoded = path.encode("utf-8", errors="surrogatepass")
                    prefix = str(len(encoded)).encode("ascii") + b":" + encoded
                first = positions[pos_offset + start][1]
                for i in range(start, end):
                    if key:
                        exact.update(prefix)
                        ModuleUnitCompiler._append_key_field(exact, str(positions[pos_offset + i][1]))
                        ModuleUnitCompiler._append_key_field(exact, user_lines[i])
                    if not receipt:
                        continue
                    stop = i + 1
                    if stop < end and positions[pos_offset + stop][1] == first + (stop - start):
                        continue
                    ModuleUnitCompiler._append_key_field(runs, path)
                    ModuleUnitCompiler._append_key_field(runs, str(first))
                    ModuleUnitCompiler._append_key_field(runs, str(stop - start))
                    ModuleUnitCompiler._append_key_field(runs, "\n".join(user_lines[start:stop]))
                    start = stop
                    if stop < end:
                        first = positions[pos_offset + stop][1]
            return exact.hexdigest(), runs.hexdigest()

        def render(group: str) -> tuple[str, str, str, bool]:
            row = previous.get(group)
            # Cold sources produce both streams in one walk. Only a changed
            # or damaged candidate needs a second pass for its exact key.
            value, runs = source_rows(group, key=row is None, receipt=True)
            if row is not None:
                if len(row.source_digest) == 64 and row.source_receipt == self.source_receipt(row.source_digest, runs):
                    return group, row.source_digest, row.source_receipt, True
                value, _ = source_rows(group, key=True, receipt=False)
            return group, value, self.source_receipt(value, runs), False

        self.source_digests: dict[str, str] = {}
        self.source_receipts: dict[str, str] = {}
        self.reused_source_keys = 0
        for group, value, receipt, reused in ProgramInterface.render_groups(
            self.topo_order, render, jobs, profile, "modular-input"
        ):
            self.source_digests[group] = value
            self.source_receipts[group] = receipt
            self.reused_source_keys += int(reused)
        if profile is not None and previous:
            profile[f"modular-source-reused={self.reused_source_keys}"] = 0.0

        native_by_group: dict[str, list[tuple[str, str]]] = {}
        for mod_path, digest in source.module_native_digests:
            owner = self.groups.group_of(source.graph.identity(mod_path))
            if owner:
                native_by_group.setdefault(owner, []).append((mod_path, digest))
        for owner, pairs in native_by_group.items():
            pairs.sort(key=lambda item: item[0])
            h = hashlib.sha256()
            for mod_path, digest in pairs:
                ModuleUnitCompiler._append_key_field(h, mod_path)
                ModuleUnitCompiler._append_key_field(h, digest)
            self.native_digests[owner] = h.hexdigest()

        edge_rows: dict[str, list[str]] = {}
        self.outgoing = source.graph.group_imports(self.groups, edge_rows=edge_rows)
        for grp in self.topo_order:
            rows = sorted(edge_rows.get(grp, ()))
            self.import_edge_digests[grp] = ModularTextWriter.sha256_text("\n".join(rows))
            # A redundant direct import can change a package header prefix
            # without changing file order or the transitive closure.
            file_order.append(self.import_edge_digests[grp])
        self.file_order_digest = ModularTextWriter.sha256_text("\n".join(file_order))
        self.reached = ModuleGroupClosures(self.outgoing)

    def unit_inputs(self, source: ResolvedSource) -> ModuleSourceInputs | None:
        """Reuse only a complete, unqualified scan with identical unit key bytes."""
        if source is not self._source or source.qualified_names or source.stdlib_source:
            return None
        if len(source.source_positions) > len(self.user_lines):
            return None
        if any(path != identity for path, identity in self.file_identity_of.items()):
            return None
        counts = {
            group: sum(end - start for start, end in spans) for group, spans in self.line_spans_by_group.items()
        }
        if sum(counts.values()) != len(source.source_positions):
            return None
        # The scan includes empty graph vertices. Unit keys cover only groups
        # with lines, in first-line order, even when an include splits a run.
        digests = {group: self.source_digests[group] for group in counts}
        return ModuleSourceInputs(self.groups, digests, counts, self.reached, self.line_numbers)

    def include_dependencies(self, groups: set[str]) -> None:
        """Expand many roots together. SCCs occur after all their imports."""
        if groups:
            for group in reversed(self.topo_order):
                if group in groups:
                    groups.update(self.outgoing[group])

    def include_importers(self, groups: set[str]) -> None:
        """Mark every group reaching any of the supplied owners."""
        if groups:
            for group in self.topo_order:
                if group not in groups and not groups.isdisjoint(self.outgoing[group]):
                    groups.add(group)

    def invocation_users(self, source: ResolvedSource) -> set[str]:
        """Include indirect readers. An unowned invocation applies everywhere."""
        owners: set[str] = set()
        for decl in source.native_declarations:
            origin = getattr(decl, "source_file", None)
            if isinstance(origin, NativeHeaderSource) and origin.invocation:
                owners.add(self.groups.group_of(str(origin)))
        if "" not in owners:
            self.include_importers(owners)
        return owners


class ModularAnalysisInputs:
    """Carry analysis keys forward over the current import DAG.

    The generation digest binds the prior keys to their records.
    Its file-order digest includes every direct edge. With the graph fixed,
    a group can retain its key when each direct import has retired with
    unchanged semantic inputs throughout its closure. Only foreign-body
    readers also depend on the source bytes of those imports.
    """

    def __init__(self, scan: ModularGroupScan, prior: ModularGenerationRecord | None):
        self.scan = scan
        self.rows = {row.group: row for row in prior.group_rows} if prior else {}
        self.records = {record.group: record for record in prior.group_records} if prior else {}
        self.dependency_edits: set[str] = set()
        self.changed: set[str] = set()
        self._stable: set[str] = set()
        self._projected: dict[str, set[str]] = {}
        self._exposed: dict[str, set[str]] | None = None
        self._symbol_owners: dict[str, str] | None = None
        self.retained = 0
        self._same_graph = bool(
            prior
            and not prior.qualified_names
            and prior.stdlib_source_digest == scan.stdlib_source_digest
            and prior.file_order_digest == scan.file_order_digest
            and prior.group_order == scan.topo_order
            and len(self.rows) == len(prior.group_rows) == len(self.records) == len(prior.group_records)
            and len(self.rows) == len(scan.topo_order)
        )
        if prior is None:
            return
        touched: set[str] = set()
        for group in scan.topo_order:
            row = self.rows.get(group)
            if not touched.isdisjoint(scan.outgoing[group]):
                self.dependency_edits.add(group)
                touched.add(group)
            if row is None or row.source_digest != scan.source_digests[group]:
                touched.add(group)
                self.changed.add(group)
            elif row.native_digest != scan.native_digests.get(group, ""):
                self.changed.add(group)
            if self._same_graph:
                old = self.records.get(group)
                self._same_graph = bool(
                    row
                    and old
                    and len(row.analysis_key) == 64
                    and all(c in "0123456789abcdef" for c in row.analysis_key)
                    and row.source_digest == old.source_digest
                    and row.native_digest == old.native_digest
                    and row.btri_digest == old.btri_digest
                    and row.btrs_digest == old.btrs_digest
                    and row.header_hash == old.header_hash
                    and row.interface_content_hash == old.interface_content_hash
                )

    def independent_edit(self, group: str) -> bool:
        """Only combine edited sources whose entire import closure is unchanged."""
        if not self._same_graph or group not in self.changed or group in self.dependency_edits:
            return False
        before = self.records[group]
        return (
            not before.needs_foreign_bodies
            and not before.preproc_texts
            and not before.has_pruned_bodies
            and not before.native_digest
            and not self.scan.native_digests.get(group)
        )

    def independent_frontier(self) -> bool:
        """A single wave can handle even a dense set of plain sibling edits."""
        if len(self.changed) < 2:
            return False
        first = next(iter(self.changed))
        imports = self.scan.outgoing[first] - {first}
        return all(
            self.independent_edit(group) and self.scan.outgoing[group] - {group} == imports
            for group in self.changed
        )

    def crosses_owners(self, group: str, changes: set[str]) -> bool:
        """Index the original overload families once, before any owner can be replaced."""
        if not changes:
            return False
        if self._symbol_owners is None:
            owners: dict[str, str] = {}
            for owner, record in self.records.items():
                for name in record.symbol_names:
                    if owners.setdefault(name, owner) != owner:
                        owners[name] = ""
            self._symbol_owners = owners
        return any(self._symbol_owners.get(name, group) != group for name in changes)

    def work_order(self, independent: bool) -> list[str]:
        """Retire clean prerequisites before the edit frontier, preserving order within each set."""
        order = self.scan.topo_order
        if not independent:
            return list(order)
        # All edits are independent. No prerequisite can depend on an edit,
        # and each group still retires before any of its consumers.
        ready: list[str] = []
        edits: list[str] = []
        callers: list[str] = []
        for group in order:
            if group in self.changed:
                edits.append(group)
            elif group in self.dependency_edits:
                callers.append(group)
            else:
                ready.append(group)
        return ready + edits + callers

    @staticmethod
    def same_reads(before: ModularGroupRecord, current: ModularGroupRecord) -> bool:
        return before is current or (
            before.needs_foreign_bodies == current.needs_foreign_bodies and before.used_entries == current.used_entries
        )

    @staticmethod
    def changed_entries(before: ModularGroupRecord, current: ModularGroupRecord) -> set[str] | None:
        """Match the ordered inventory before projecting signatures, layouts or inferred effects."""
        if (
            not current.entry_shape
            or before.entry_shape != current.entry_shape
            or before.symbol_names != current.symbol_names
            or before.method_names != current.method_names
            or len(before.entry_hashes) != len(current.symbol_names)
            or len(current.entry_hashes) != len(current.symbol_names)
            or len(before.method_hashes) != len(current.method_names)
            or len(current.method_hashes) != len(current.method_names)
        ):
            return None
        changed = {
            name
            for name, old, new in zip(current.symbol_names, before.entry_hashes, current.entry_hashes, strict=True)
            if old != new
        }
        changed.update(
            name
            for name, old, new in zip(current.method_names, before.method_hashes, current.method_hashes, strict=True)
            if old != new
        )
        return changed

    @classmethod
    def stable_record_arguments(
        cls, before: ModularGroupRecord, current: ModularGroupRecord, arguments: Mapping[str, str]
    ) -> bool:
        """A class argument reads the whole class, including every method effect."""
        if (
            not arguments
            or before.native_digest != current.native_digest
            or before.symbol_files != current.symbol_files
            or len(current.symbol_names) != len(current.symbol_files)
            or before.type_names != current.type_names
            or before.type_files != current.type_files
            or len(current.type_names) != len(current.type_files)
            or before.qualifiable_names != current.qualifiable_names
            or before.qualifiable_files != current.qualifiable_files
            or before.interface_content_hash != before.header_hash
            or current.interface_content_hash != current.header_hash
            or not current.entry_shape
        ):
            return False
        names = set(current.symbol_names)
        types = set(current.type_names)
        if (
            len(names) != len(current.symbol_names)
            or len(types) != len(current.type_names)
            or not types.issuperset(arguments)
            or not names.issuperset(arguments)
        ):
            return False
        changed = cls.changed_entries(before, current)
        if (
            not changed
            or not changed.isdisjoint(arguments)
            or not changed.isdisjoint(before.exposed_entries)
            or not changed.isdisjoint(current.exposed_entries)
        ):
            return False
        if arguments.keys().isdisjoint(current.qualifiable_names):
            return True
        if len(current.qualifiable_names) != len(current.qualifiable_files):
            return False
        # Method slots supplement the class hash, never replace it for a type
        # argument. Do not accept a changed split method even on its own.
        return all(name.partition(".")[0] not in arguments for name in changed)

    def _stable_imports(self, group: str) -> bool:
        return all(dep == group or dep in self._stable for dep in self.scan.outgoing[group])

    def previous_key(self, group: str, consumer: ModularGroupRecord | None) -> str:
        if not self._same_graph or group in self.changed or consumer is None:
            return ""
        if consumer.needs_foreign_bodies and group in self.dependency_edits:
            return ""
        if not self._stable_imports(group) or not self.same_reads(self.records[group], consumer):
            return ""
        if self._projected:
            direct = self.scan.outgoing[group] - {group}
            for dep in direct:
                changes = self._projected.get(dep)
                if not changes:
                    continue
                if consumer.needs_foreign_bodies or not changes.isdisjoint(consumer.used_entries):
                    return ""
                # The key also reads exposed declarations, including those
                # reached through a different direct import of this consumer.
                if self._exposed and any(
                    name in self._exposed and not self._exposed[name].isdisjoint(direct) for name in changes
                ):
                    return ""
        self.retained += 1
        return self.rows[group].analysis_key

    def _mark_stable(self, group: str, projected: set[str] | None = None) -> None:
        self._stable.add(group)
        if not projected and not self._projected:
            return
        changes = set(projected or ())
        for dep in self.scan.outgoing[group]:
            if dep != group and dep in self._projected:
                changes.update(self._projected[dep])
        if changes:
            self._projected[group] = changes

    def retire(self, group: str, current: ModularGroupRecord, projected: set[str] | None = None) -> None:
        """Compare a changed provider once. Any uncertainty keeps the full key computation."""
        if not self._same_graph or not self._stable_imports(group):
            return
        old = self.records[group]
        if current is old:
            self._mark_stable(group)
            return
        if (
            current.group != group
            or current.source_digest != self.scan.source_digests[group]
            or old.native_digest != current.native_digest
            or old.entry_shape != current.entry_shape
            or old.symbol_names != current.symbol_names
            or old.method_names != current.method_names
            or old.exposed_entries != current.exposed_entries
        ):
            return
        # An effect or an embedded layout can change without any change
        # to this group's source signature. Propagate only the changed names.
        entries_changed = old.entry_hashes != current.entry_hashes
        if (
            projected is None
            and old.interface_content_hash == current.interface_content_hash
            and old.header_hash == current.header_hash
            and (
                old.btrs_digest != current.btrs_digest
                or (
                    entries_changed
                    and old.source_digest == current.source_digest
                    and any(
                        dep != group
                        and dep in self._projected
                        and not self._projected[dep].isdisjoint(current.used_entries)
                        for dep in self.scan.outgoing[group]
                    )
                )
            )
        ):
            projected = self.changed_entries(old, current)
        if projected and current.entry_shape:
            # Index the previous declarations once. Stable imports guarantee
            # identical exposures. Only expand names that actually changed.
            if self._exposed is None:
                self._exposed = {}
                for owner, record in self.records.items():
                    for name in record.exposed_entries:
                        self._exposed.setdefault(name, set()).add(owner)
            for name in projected:
                if name in self._exposed:
                    self.scan.include_importers(self._exposed[name])
            self._mark_stable(group, projected)
            return
        elif (
            old.interface_content_hash != current.interface_content_hash
            or old.btrs_digest != current.btrs_digest
            or entries_changed
            or old.method_hashes != current.method_hashes
        ):
            return
        self._mark_stable(group)


class ModularPackageProofs:
    """Complete interface and effect digests shared by package callers in one analysis."""

    def __init__(self, scan: ModularGroupScan) -> None:
        self.scan = scan
        self._digests: dict[str, str] = {}
        self._whole: set[str] = set()
        self._entries: dict[str, str] = {}
        self._scopes: dict[str, str] = {}
        self._providers: dict[str, dict[str, str]] = {}
        self._contracts: dict[str, dict[str, str]] = {}

    def live_templates(self, group: str, declarations: Sequence[Any], templates: set[str]) -> None:
        """Pair the complete interface with its contract before specialization rewrites the tree."""
        if group in self._contracts:
            return
        self._contracts[group] = {}
        if ModularCompiler.declarations_need_foreign_bodies(declarations, True):
            return
        ordinary = []
        for decl in declarations:
            if isinstance(decl, ClassDecl) and decl.generic_params:
                if (
                    decl.parent
                    or decl.interfaces
                    or decl.is_abstract
                    or not ModularCompiler._indexed_instance_class(decl)
                ):
                    return
                for member in decl.members:
                    if isinstance(member, MethodDecl) and (
                        member.generic_params
                        or member.generic_value_params
                        or member.decorators
                        or member.gpu
                        or member.dsp_mode
                        or member.is_ui
                        or member.body is None
                    ):
                        return
            else:
                ordinary.append(decl)
        # A local utility can create an instance without the importing
        # caller mentioning it. Keep that provider's entire implementation.
        names: set[str] = set()
        StdlibReachability.mentioned_names(ordinary, names)
        if len(ordinary) == len(declarations) or not names.isdisjoint(templates):
            return
        full = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body)
        contract = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body, template_bodies=False)
        complete, projected = [], []
        for decl in declarations:
            generic = isinstance(decl, ClassDecl) and decl.generic_params
            rendered = full.render(decl)
            if "__LINE__" in rendered or "__FILE__" in rendered:
                return
            digest = ModularTextWriter.sha256_text(rendered)
            complete.append(digest)
            projected.append(ModularTextWriter.sha256_text(contract.render(decl)) if generic else digest)
        original = ModularTextWriter.sha256_text("".join(complete))
        self._contracts[group][original] = ModularTextWriter.sha256_text("".join(projected))

    def _dependency_key(
        self, record: ModularGroupRecord, interface: str, linked: Sequence[str], kind: str
    ) -> str:
        stamp = ModularTextWriter()
        stamp.write_str(self.scan.import_edge_digests[record.group])
        stamp.write_str(interface)
        stamp.write_str(record.btrs_digest)
        stamp.write_str(record.native_digest)
        stamp.write_strings(linked)
        return ProgramInterface.cache_key(kind, record.group, stamp.finish())

    def include(self, roots: set[str], records: Mapping[str, ModularGroupRecord]) -> None:
        """Extend the proof for new owners. A missing or mismatched dependency blocks its importers."""
        needed = roots - self._digests.keys()
        if not needed:
            return
        self.scan.include_dependencies(needed)
        self.include_closure(needed, records)

    def include_closure(self, needed: set[str], records: Mapping[str, ModularGroupRecord]) -> None:
        """Verification has already marked these owners and their dependencies."""
        scan = self.scan
        for group in scan.topo_order:
            if group not in needed or group in self._digests:
                continue
            rec = records.get(group)
            if rec is None or rec.group != group or rec.source_digest != scan.source_digests[group]:
                continue
            if rec.native_digest != scan.native_digests.get(group, ""):
                continue
            if len(rec.interface_content_hash) != 64 or len(rec.btrs_digest) != 64:
                continue
            deps = sorted(scan.outgoing[group] - {group})
            if any(dep not in self._digests for dep in deps):
                continue
            linked = [self._digests[dep] for dep in deps]
            self._digests[group] = self._dependency_key(
                rec, rec.interface_content_hash, linked, "package-dependencies-v1"
            )
            if not rec.entry_shape and self._whole.issuperset(deps):
                self._whole.add(group)
            # The replacement is local to checked package consumers. Keep
            # every dependency, native input and effect summary exact.
            if group in self._contracts and not rec.entry_shape and not rec.native_digest:
                contract = self._contracts[group].get(rec.interface_content_hash)
                if contract:
                    self._scopes[group] = self._dependency_key(rec, contract, linked, "package-live-template-v1")
            if (
                PrebuiltStdlib._shareable(rec, package=True)
                and len(rec.symbol_names) == len(rec.entry_hashes)
                and len(rec.method_names) == len(rec.method_hashes)
            ):
                self._index_provider(rec, deps)

    def _index_provider(self, record: ModularGroupRecord, deps: Sequence[str]) -> None:
        """Bind the visible shape once per owner, carrying exact digests across unindexed edges."""
        group = record.group
        hashes = dict(zip(record.symbol_names, record.entry_hashes, strict=True))
        hashes.update(zip(record.method_names, record.method_hashes, strict=True))
        if not hashes or len(hashes) != len(record.symbol_names) + len(record.method_names):
            return
        for name, digest in hashes.items():
            self._providers.setdefault(name, {})[group] = digest
        if len(hashes) == 1 and self._scopes.keys().isdisjoint(deps):
            return
        shape = ModularTextWriter()
        shape.write_str(self.scan.import_edge_digests[group])
        shape.write_str(record.entry_shape)
        shape.write_strings(record.symbol_names)
        shape.write_strings(record.method_names)
        shape.write_strings([self._scopes.get(dep, self._digests[dep]) for dep in deps])
        # Defaults and inferred types carry their own reads through every
        # intermediate caller, even if the importer never names those inputs.
        if self._append_reads(shape, group, record.exposed_entries):
            self._scopes[group] = ProgramInterface.cache_key("package-provider-v1", group, shape.finish())

    def _append_reads(self, stamp: ModularTextWriter, group: str, names: Sequence[str]) -> bool:
        """Bind all visible owners of each read. A unique direct hit needs no transitive row."""
        direct = self.scan.outgoing[group]
        stamp.write_strings(names)
        for name in names:
            rows = self._providers.get(name)
            if not rows:
                return False
            matches = sorted(
                owner for owner in rows if owner == group or owner in direct or owner in self.scan.reached[group]
            )
            if not matches:
                return False
            stamp.write_int(len(matches))
            for owner in matches:
                stamp.write_str(owner)
                stamp.write_str(rows[owner])
        return True

    def package_key(self, record: ModularGroupRecord, receipt: str) -> str:
        """Use the indexed import graph only if every recorded read can be resolved."""
        group = record.group
        if not receipt or group not in self._digests:
            return ""
        direct = self.scan.outgoing[group] - {group}
        if group not in self._scopes or self._scopes.keys().isdisjoint(direct):
            return self.key(group, receipt)
        stamp = ModularTextWriter()
        stamp.write_str(receipt)
        stamp.write_str(self.scan.source_digests[group])
        stamp.write_str(self._scopes[group])
        stamp.write_str(record.interface_content_hash)
        stamp.write_str(record.btrs_digest)
        stamp.write_str(record.native_digest)
        if not self._append_reads(stamp, group, record.used_entries):
            return self.key(group, receipt)
        return ProgramInterface.cache_key("package-analysis-entries-v2", group, stamp.finish())

    def key(self, group: str, receipt: str) -> str:
        # A private body is an input of its owner only. The locator can carry
        # an older receipt, but must reproduce the key with today's complete facts.
        if not receipt or group not in self._digests:
            return ""
        stamp = receipt + self.scan.source_digests[group] + self._digests[group]
        return ProgramInterface.cache_key("package-analysis-v1", group, stamp)

    def bind_entries(self, record: ModularGroupRecord) -> None:
        """Seal only complete SDK records, in dependency order. A live summary has no entry inventory."""
        group = record.group
        if group in self._entries or record.needs_foreign_bodies:
            return
        linked = []
        for dep in self.scan.outgoing[group]:
            if dep == group:
                continue
            if dep not in self._entries:
                return
            if self._entries[dep]:
                linked.append(self._entries[dep])
        # Empty is a closed subtree with no projected inputs. It can still
        # contribute to a sibling's key through the ordinary interface proof.
        if not (linked or record.entry_shape or record.used_entries or record.exposed_entries):
            self._entries[group] = ""
            return
        stamp = ModularTextWriter()
        stamp.write_str(record.entry_shape)
        if record.entry_shape:
            stamp.write_strings(record.symbol_names)
            stamp.write_strings(record.entry_hashes)
            stamp.write_strings(record.method_names)
            stamp.write_strings(record.method_hashes)
        stamp.write_strings(record.used_entries)
        stamp.write_strings(record.exposed_entries)
        # Each digest already names its owner. Import order and all edges
        # are bound by the ordinary proof, including unindexed siblings.
        stamp.write_strings(sorted(linked))
        self._entries[group] = ProgramInterface.cache_key("stdlib-entries-v1", group, stamp.finish())

    def stdlib_key(self, group: str, receipt: str, key: str) -> str:
        """Bind the generation key to all its inputs without materializing a transitive row on read."""
        if not receipt or len(key) != 64 or not all(c in "0123456789abcdef" for c in key):
            return key
        entries = self._entries.get(group)
        if entries and group in self._digests:
            return "s2:" + key + self.key(group, receipt + key + entries)
        return "s1:" + key + self.key(group, receipt + key) if group in self._whole else key


class PrebuiltStdlib:
    """Reuse checked stdlib and package owners across module builds.

    Semantic receipts bind dependency sources and summaries transitively.
    A syntax hit still runs every semantic check.
    """

    KIND = "stdlib-prebuilt-v3"
    INTERFACE_KIND = "stdlib-complete-interface-v1"
    PACKAGE_KIND = "package-complete-interface-v1"
    PACKAGE_OWNER_KIND = "package-prebuilt-v3"
    PACKAGE_CALLER_KIND = "package-caller-v2"

    def __init__(
        self,
        source: ResolvedSource,
        frontend: FrontendStage,
        *,
        require_reachability: bool = False,
        scan: ModularGroupScan | None = None,
        jobs: int = 1,
        profile: dict[str, float] | None = None,
    ):
        if scan is None or scan._source is not source:
            scan = ModularGroupScan(source, jobs, profile)
        self.scan = scan
        self._source = source
        self._body_dependencies: set[str] | None = None
        self._require_reachability = require_reachability
        self.stdlib = {
            group
            for group, files in scan.files_by_group.items()
            if files and all(frontend._compiler_resolved_stdlib_import(source, path) for path in files)
        }
        self.candidates = self.stdlib - scan.native_digests.keys()
        self._inputs: dict[str, str] = {}
        self._caller_scopes: dict[str, str] = {}
        self._scope_cursor = 0
        self._provisional: dict[str, str] = {}
        self._replayable_stdlib: set[str] = set()
        self._sdk_history: dict[str, str] = {}
        self._native_scopes: dict[str, str] = {}
        self._binding_identity = ""
        self._analysis_keys: dict[str, str] = {}
        self._proofs = ModularPackageProofs(scan)
        self._publishing_owners = False
        self._verified_stdlib_keys: dict[str, str] = {}
        self._mentions: dict[str, tuple[str, ...]] = {}
        self._by_group: dict[str, list[Any]] = {}
        self._type_owners: dict[str, list[tuple[str, Any]]] | None = None
        self._layouts: dict[str, StructDecl] = {}
        self._stdlib_layouts: dict[str, set[str]] = {}
        self.verified_summaries: dict[str, ModularPreparedSummary] = {}
        self.retry_groups: frozenset[str] = frozenset()
        self.retry_receipts: dict[str, str] = {}
        self.eligible: set[str] = set()
        self.records: dict[str, ModularGroupRecord] = {}
        self.shards: dict[str, int] = {}
        self.interfaces: dict[str, list[Any]] = {}
        self._mixed_syntax: set[str] = set()
        self.package_keys: dict[str, str] = {}
        # Binding owners may lend source syntax, never semantic records.
        self.wrapper_keys: dict[str, str] = {}
        self._native_suppliers: dict[str, tuple[str, ...]] = {}
        self.package_exports: frozenset[str] = frozenset()
        self.package_native_context = ""
        self.native_names: set[str] = set()
        self.package_owners: dict[str, ModularPackageOwner] = {}
        self.package_hits = 0
        self._store: ModuleUnitStore | None = None
        self._input_path: str | None = None
        self.pending_interfaces: dict[str, bytes] = {}
        self.pending_local: dict[str, bytes] = {}
        self._context = ""
        self._bodies: dict[str, tuple[list[Any], dict[int, str], Sequence[CallableSummary]]] = {}
        self.elided: dict[int, str] = {}
        self.effects = ModularImportedEffects()

    def covered_by_dsp_root(self, roots: Sequence[tuple[str, str]]) -> bool:
        """Keep the full DSP context when a root governs any stdlib declaration."""
        for group in self.stdlib:
            for path in self.scan.files_by_group[group]:
                if any(path == root or path.startswith(os.path.join(root, "")) for _, root in roots):
                    return True
        return False

    def syntax_context(self, options: CompilerOptions) -> str:
        """Match the cold SDK key even when the app needs its own reachability or DSP roots."""
        source = self._source
        roots = source.dsp_only_roots
        return ModularCompiler.context_digest(
            options,
            source.native_plan.target.label,
            source.native_plan.preprocessor_definitions(),
            roots if roots and self.covered_by_dsp_root(roots) else (),
            syntax_only=True,
        )

    @staticmethod
    def _complete(decls: Sequence[Any], *, full_bodies: bool = False) -> bool:
        """Accept source declarations whose BTRI contains every node."""
        for decl in decls:
            if isinstance(decl, (InterfaceDecl, EnumDecl, RichEnumDecl, TypedefDecl, StructDecl, ast.VarDeclStmt)):
                continue
            if full_bodies and isinstance(decl, (FunctionDecl, ClassDecl)):
                continue
            if isinstance(decl, FunctionDecl):
                if decl.gpu is None and not decl.dsp_mode:
                    return False
            elif isinstance(decl, ClassDecl):
                if not (decl.generic_params or decl.generic_value_params) and any(
                    not isinstance(member, ast.FieldDecl) for member in decl.members
                ):
                    return False
            else:
                return False
        return bool(decls)

    @staticmethod
    def _plain_class(decl: ClassDecl) -> bool:
        return not (
            decl.generic_params
            or decl.generic_value_params
            or decl.parent
            or decl.interfaces
            or decl.is_aspect
            or decl.decorators
            or decl.is_ui
            or decl.dsp_mode
            or decl.is_abstract
        )

    def _direct_types(self, group: str, required: set[str]) -> bool:
        """Each referenced foreign type must have one visible, direct owner."""
        if not required:
            return True
        # Include non-types and aliases, which can shadow a type. A unique
        # spelling needs only a direct edge, never a transitive row.
        if self._type_owners is None:
            self._type_owners = {}
            for owner, declarations in self._by_group.items():
                for decl in declarations:
                    name = decl.alias if isinstance(decl, TypedefDecl) else getattr(decl, "name", "")
                    if name:
                        self._type_owners.setdefault(name, []).append((owner, decl))
        direct = self.scan.outgoing[group]
        for name in required:
            owners = self._type_owners.get(name, ())
            found = False
            for dep, decl in owners:
                if dep not in direct and len(owners) > 1 and dep not in self.scan.reached[group]:
                    continue
                if found or dep not in direct or dep not in self.candidates:
                    return False
                if isinstance(decl, StructDecl):
                    if name not in self._stdlib_layouts.get(dep, ()):
                        return False
                elif not isinstance(decl, ClassDecl) or not self._plain_class(decl) or decl.must_close:
                    return False
                found = True
            if not found:
                return False
        return True

    def _direct_layouts(self, group: str) -> set[str]:
        """Expose only records declared by a checked direct SDK import."""
        visible: set[str] = set()
        if not self._stdlib_layouts:
            return visible
        for dep in self.scan.outgoing[group]:
            visible.update(self._stdlib_layouts.get(dep, ()))
        return visible

    @staticmethod
    def _owns_bodies(decls: Sequence[Any], layouts: set[str] | None = None) -> bool:
        """Only a group with no template definitions can own all of its bodies.

        Concrete uses of imported templates still need live analysis. A mixed
        owner can have new instance fragments in a later importing app.
        """
        has_owner = False
        for decl in decls:
            if layouts is not None and isinstance(decl, ast.VarDeclStmt):
                if not ModularCompiler._literal_constant(decl):
                    return False
                has_owner = True
                continue
            if layouts is not None and isinstance(decl, StructDecl):
                if decl.name in layouts or not ModularCompiler._scalar_record(decl, layouts):
                    return False
                layouts.add(decl.name)
                has_owner = True
                continue
            if isinstance(decl, (ast.ImportDecl, EnumDecl, StructDecl)):
                continue
            if isinstance(decl, ClassDecl):
                if not PrebuiltStdlib._plain_class(decl):
                    return False
                members = decl.members
            elif isinstance(decl, FunctionDecl):
                members = (decl,)
            else:
                return False
            for member in members:
                if isinstance(member, ast.FieldDecl):
                    continue
                if isinstance(member, MethodDecl) and (
                    member.generic_params or member.generic_value_params or member.is_abstract or member.is_override
                ):
                    return False
                if (
                    not isinstance(member, (FunctionDecl, MethodDecl))
                    or member.body is None
                    or member.gpu
                    or member.dsp_mode
                    or member.decorators
                    or member.is_realtime
                    or member.is_ui
                    or member.name in ("main", "btrc_main", "__del__")
                ):
                    return False
                has_owner = True
        return has_owner and not ModularCompiler.declarations_need_foreign_bodies(decls)

    @staticmethod
    def _record_tag(base: str) -> str:
        # Keep value fields distinct from callable identifiers and static methods.
        return base if base.startswith("struct ") else "struct " + base

    @staticmethod
    def _package_call(call: ast.CallExpr) -> str:
        """Only direct functions and explicit utility methods have a unique result here."""
        callee = call.callee
        if call.generic_args:
            return ""
        if isinstance(callee, ast.Identifier):
            return callee.name
        if (
            isinstance(callee, ast.FieldAccessExpr)
            and not callee.optional
            and not callee.arrow
            and isinstance(callee.obj, ast.Identifier)
        ):
            return f"{callee.obj.name}.{callee.field}"
        return ""

    @staticmethod
    def _known_locals(
        identifiers: set[str],
        locals_by_name: Mapping[str, str],
        field_reads: Sequence[ast.FieldAccessExpr],
        field_types: Mapping[str, str] | None,
    ) -> bool:
        if not identifiers <= locals_by_name.keys():
            return False
        for read in field_reads:
            # Follow the actual receiver type at every step, never just the leaf name.
            path = []
            receiver: Any = read
            while isinstance(receiver, ast.FieldAccessExpr):
                if receiver.optional or receiver.arrow:
                    return False
                path.append(receiver.field)
                receiver = receiver.obj
            if not field_types:
                return False
            if isinstance(receiver, ast.Identifier):
                tag = locals_by_name.get(receiver.name)
            elif isinstance(receiver, ast.CallExpr):
                label = PrebuiltStdlib._package_call(receiver)
                if not label or label.partition(".")[0] in locals_by_name:
                    return False
                tag = field_types.get(f"{label}()")
            else:
                return False
            if not tag:
                return False
            for member in reversed(path):
                tag = field_types.get(f"{tag}.{member}")
                if not tag:
                    return False
        return True

    @staticmethod
    def _elidable(
        decls: Sequence[Any],
        required_classes: set[str],
        package_names: set[str] | None = None,
        *,
        field_types: Mapping[str, str] | None = None,
        package_seed: bool = False,
        sdk_layouts: set[str] | None = None,
    ) -> bool:
        # No app-dependent dispatch, synthesized bodies, foreign body reads
        # or implicit generic demands may be hidden behind an elided body.
        pending = []
        identifiers: set[str] = set()
        local_names: dict[str, str] = {}
        field_reads: list[ast.FieldAccessExpr] = []
        value_records = package_seed or bool(field_types)
        local_types = {decl.name for decl in decls if isinstance(decl, (ClassDecl, EnumDecl))}
        local_layouts: set[str] = set()
        for decl in decls:
            if isinstance(decl, ast.ImportDecl):
                continue
            if package_seed and isinstance(decl, ast.VarDeclStmt) and ModularCompiler._literal_constant(decl):
                continue
            if value_records and isinstance(decl, StructDecl):
                # _owns_bodies checked the entire layout before this walk.
                local_layouts.add(decl.name)
                continue
            if isinstance(decl, ClassDecl):
                if decl.must_close:
                    return False
                for member in decl.members:
                    if isinstance(member, ast.FieldDecl) and (
                        member.is_weak
                        or member.is_state
                        or member.is_private_static
                        or member.access == "class"
                        or member.decorators
                    ):
                        return False
                    pending.append(member)
            elif isinstance(decl, FunctionDecl):
                pending.append(decl)
            elif isinstance(decl, EnumDecl) and not decl.decorators:
                pending.extend(decl.values)
            else:
                return False
        while pending:
            node = pending.pop()
            if package_names is not None:
                if isinstance(node, (FunctionDecl, MethodDecl)):
                    # A parameter from a sibling cannot satisfy a free name.
                    if not PrebuiltStdlib._known_locals(identifiers, local_names, field_reads, field_types):
                        return False
                    identifiers.clear()
                    local_names.clear()
                    field_reads.clear()
                elif isinstance(node, (ast.Param, ast.VarDeclStmt)):
                    # A shadowed receiver has no unique type in this syntax walk.
                    tag = ""
                    if value_records and node.type is not None and node.name not in local_names:
                        candidate = PrebuiltStdlib._record_tag(node.type.base)
                        if candidate in package_names:
                            tag = candidate
                    local_names[node.name] = tag
                elif isinstance(node, ast.Identifier):
                    if node.name not in package_names and "const " + node.name not in package_names:
                        identifiers.add(node.name)
                elif isinstance(node, ast.CallExpr):
                    if PrebuiltStdlib._package_call(node) not in package_names:
                        return False
                elif isinstance(node, ast.FieldAccessExpr):
                    if node.optional or node.arrow:
                        return False
                    if not isinstance(node.obj, ast.Identifier) or f"{node.obj.name}.{node.field}" not in package_names:
                        field_reads.append(node)
                        # Check the chain once, but still walk a factory call's
                        # arguments for hidden dependencies and generic uses.
                        root = node.obj
                        while isinstance(root, ast.FieldAccessExpr):
                            root = root.obj
                        if isinstance(root, ast.CallExpr):
                            pending.append(root)
                        continue
                elif isinstance(node, (ast.SelfExpr, ast.SizeofType)) or (
                    isinstance(node, TypeExpr) and node.base in local_types
                ):
                    return False
            if isinstance(node, STRING_CONSTANT_NODES):
                continue
            # Keep jumps and the scopes they cross available for lifetime checks.
            if isinstance(node, (ast.GotoStmt, ast.LabelStmt)):
                return False
            if isinstance(node, ast.SizeofType):
                # sizeof(local) is syntactically ambiguous until name resolution.
                if node.type.generic_args or node.type.is_array or node.type.pointer_depth:
                    return False
                continue
            elif isinstance(node, TypeExpr):
                if node.pointer_depth or node.is_array or node.generic_args:
                    return False
                tag = node.base.removeprefix("struct ")
                if sdk_layouts and tag in sdk_layouts:
                    if not ModularCompiler._plain_value_type(node):
                        return False
                    if tag not in local_layouts:
                        required_classes.add(tag)
                    continue
                if (
                    value_records
                    and package_names is not None
                    and PrebuiltStdlib._record_tag(node.base) in package_names
                ):
                    if not ModularCompiler._plain_value_type(node):
                        return False
                    continue
                if node.base not in local_types and node.base not in {
                    "void",
                    "string",
                    "bool",
                    "char",
                    "unsigned char",
                    "signed char",
                    "size_t",
                    "short",
                    "int",
                    "uint",
                    "long",
                    "long long",
                    "unsigned int",
                    "unsigned long",
                    "unsigned long long",
                    "float",
                    "double",
                }:
                    required_classes.add(node.base)
            elif isinstance(node, ast.VarDeclStmt):
                if node.type is None or node.is_state or node.is_weak:
                    return False
            elif isinstance(node, ast.BraceInitializer):
                if not value_records or node.entries:
                    return False
            elif not isinstance(
                node,
                (
                    FunctionDecl,
                    MethodDecl,
                    ast.Param,
                    ast.FieldDecl,
                    ast.EnumValue,
                    ast.SelfExpr,
                    ast.NullLiteral,
                    ast.ThrowStmt,
                    ast.IndexExpr,
                    ast.Block,
                    ast.ReturnStmt,
                    ast.IfStmt,
                    ast.ElseBlock,
                    ast.ElseIf,
                    ast.WhileStmt,
                    ast.DoWhileStmt,
                    ast.CForStmt,
                    ast.ForInitVar,
                    ast.ForInitExpr,
                    ast.BreakStmt,
                    ast.ContinueStmt,
                    ast.ExprStmt,
                    ast.IntLiteral,
                    ast.FloatLiteral,
                    ast.BoolLiteral,
                    ast.CharLiteral,
                    ast.Identifier,
                    ast.BinaryExpr,
                    ast.UnaryExpr,
                    ast.CallExpr,
                    ast.FieldAccessExpr,
                    ast.CastExpr,
                    ast.SizeofExpr,
                    ast.SizeofExprOp,
                    ast.TernaryExpr,
                    ast.AssignExpr,
                ),
            ):
                return False
            for item in fields(node):
                value = getattr(node, item.name)
                if isinstance(value, list):
                    pending.extend(v for v in value if is_dataclass(v))
                elif is_dataclass(value):
                    pending.append(value)
        return package_names is None or PrebuiltStdlib._known_locals(identifiers, local_names, field_reads, field_types)

    @staticmethod
    def _template_names(decls: Sequence[Any]) -> set[str]:
        """Conservatively exclude calls that can induce an instance without spelling its arguments."""
        names: set[str] = set()
        for decl in decls:
            if isinstance(decl, (ClassDecl, InterfaceDecl)) and (decl.generic_params or decl.generic_value_params):
                names.add(decl.name)
            members = (
                decl.members
                if isinstance(decl, ClassDecl)
                else decl.methods
                if isinstance(decl, InterfaceDecl)
                else (decl,)
            )
            for member in members:
                if isinstance(member, MethodDecl) and (member.generic_params or member.generic_value_params):
                    names.add(member.name)
                if isinstance(member, (FunctionDecl, MethodDecl, ast.MethodSig)) and (
                    member.return_type.generic_args or any(p.type.generic_args for p in member.params)
                ):
                    names.add(member.name)
                if isinstance(member, (ast.FieldDecl, PropertyDecl)) and member.type.generic_args:
                    names.add(member.name)
        return names

    @classmethod
    def retain_syntax(
        cls, scan: ModularGroupScan, group: str, own: Sequence[Any], pending: dict[str, bytes], remaining: int
    ) -> int:
        """Take the snapshot before the analyzer rewrites syntax in place."""
        if remaining and cls._complete(own, full_bodies=True):
            data = InterfaceFile.write(own, None, line_map=scan.line_numbers.relative)
            if len(data) <= remaining:
                pending[group] = data
                return remaining - len(data)
        return remaining

    @staticmethod
    def _shareable(record: ModularGroupRecord, package: bool) -> bool:
        """Cold reads, fresh writes and scoped owner updates use the same eligibility rules."""
        if record.has_pruned_bodies or record.needs_foreign_bodies or record.warnings or record.weak_targets:
            return False
        if not package:
            return True
        return bool(record.entry_shape) and not (
            record.native_digest
            or record.has_main_entry
            or record.has_realtime_safe
            or record.exports
            or record.preproc_texts
        )

    @classmethod
    def package_mentions(cls, own: Sequence[Any], available: Sequence[str]) -> tuple[str, ...] | None:
        required: set[str] = set()
        visible: set[str] = set()
        field_types: dict[str, str] = {}
        layouts: set[str] = set()
        for item in available:
            name, separator, target = item.partition("=")
            if separator:
                if not target or name in field_types:
                    return None
                field_types[name] = cls._record_tag(target)
            else:
                visible.add(name)
                if name.startswith("struct "):
                    if "." in name:  # Older owners have field names without their result types.
                        return None
                    layouts.add(name.removeprefix("struct "))
        # A scoped edit can change field order without changing these paths.
        # A renamed, removed or retyped field needs a new visibility proof.
        own_tags: set[str] = set()
        for decl in own:
            if isinstance(decl, StructDecl):
                layouts.discard(decl.name)
                own_tags.add(cls._record_tag(decl.name))
        if not cls._owns_bodies(own, layouts):
            return None
        # Scoped edits reuse the saved visibility proof only while the owner
        # still returns the same checked record at each recorded call site.
        for decl in own:
            for member in decl.members if isinstance(decl, ClassDecl) else (decl,):
                if isinstance(member, (MethodDecl, FunctionDecl)):
                    label = f"{decl.name}.{member.name}" if isinstance(decl, ClassDecl) else member.name
                    result = field_types.get(f"{label}()")
                    if result and (
                        not ModularCompiler._plain_value_type(member.return_type)
                        or result != cls._record_tag(member.return_type.base)
                    ):
                        return None
        if own_tags:
            expected = {
                f"{cls._record_tag(decl.name)}.{member.name}": cls._record_tag(member.type.base)
                for decl in own
                if isinstance(decl, StructDecl)
                for member in decl.fields
            }
            if expected != {key: tag for key, tag in field_types.items() if key.partition(".")[0] in own_tags}:
                return None
        if not cls._elidable(own, required, visible, field_types=field_types) or required:
            return None
        names: set[str] = set()
        StdlibReachability.mentioned_names(list(own), names)
        return tuple(sorted(names))

    def _select_package(
        self, group: str, own: Sequence[Any], ambiguous: set[str], live: set[str], mixed: dict[str, set[str]]
    ) -> None:
        # A provisional caller may have a freshly analyzed provider. Require
        # a checked owner or a live supplier on every path.
        deps = self.scan.outgoing[group] - {group}
        if group not in self._inputs or any(
            dep not in self.stdlib and dep not in self.eligible and dep not in mixed for dep in deps
        ):
            return
        if group in self.records and group not in self._provisional and group in live:
            return
        if group not in self.records and (group in self._mixed_syntax or self._mixed_owner(own, package=True)):
            # Never lend this owner's bodies. Its current declarations and
            # callable effects enter the complete dependency digest.
            mixed[group] = self._template_names(own)
            return
        if group in self._provisional and any(
            dep not in self.eligible and self._sdk_history.get(dep) for dep in deps
        ):
            # A changed SDK supplier must still be independent. A new
            # template, opaque native import or foreign body read is live.
            return
        available: set[str] = set()
        unavailable: set[str] = set()
        results: dict[str, TypeExpr] = {}
        pending: list[StructDecl] = []
        for provider in deps | {group}:
            library = provider in self.stdlib
            checked = not library or provider in self.eligible
            if provider in mixed:
                unavailable.update(mixed[provider])
                for name in self._native_suppliers.get(provider, ()):
                    if name in ambiguous:
                        return
                    available.add(name)
            # A factory can return a checked local record or one the factory
            # imported directly. Private dependencies do not grant type names.
            sdk_results: set[str] = set()
            if library and checked and self._stdlib_layouts:
                sdk_results = self._direct_layouts(provider)
                sdk_results.update(self._stdlib_layouts.get(provider, ()))
            if not library and provider not in self._by_group:
                return
            for decl in self._by_group.get(provider, ()):
                if provider in mixed and isinstance(decl, ClassDecl) and decl.generic_params:
                    continue
                if (
                    library
                    and checked
                    and isinstance(decl, ast.VarDeclStmt)
                    and decl.name not in ambiguous
                    and ModularCompiler._literal_constant(decl)
                ):
                    # A value can satisfy an identifier read, never a call.
                    available.add("const " + decl.name)
                    continue
                if (
                    isinstance(decl, StructDecl)
                    and (not library or provider in self._stdlib_layouts)
                    and decl.name not in ambiguous
                ):
                    available.add(self._record_tag(decl.name))
                    pending.append(decl)
                    continue
                callable_owner = checked and isinstance(decl, (FunctionDecl, ClassDecl))
                if callable_owner and isinstance(decl, ClassDecl):
                    callable_owner = all(
                        isinstance(m, MethodDecl) and m.access == "class" and not m.is_constructor for m in decl.members
                    )
                # Only direct functions and explicit static methods may be
                # borrowed from a live owner, including on historical lookup.
                if (library or provider in mixed) and not callable_owner:
                    unavailable.update(ModularCompiler._declaration_symbol_names(decl))
                    continue
                if not callable_owner or decl.name in ambiguous:
                    return
                available.add(decl.name)
                if isinstance(decl, ClassDecl):
                    for method in decl.members:
                        label = f"{decl.name}.{method.name}"
                        available.add(label)
                        if not library or (sdk_results and method.return_type.base.removeprefix("struct ") in sdk_results):
                            results[label] = method.return_type
                elif not library or (sdk_results and decl.return_type.base.removeprefix("struct ") in sdk_results):
                    results[decl.name] = decl.return_type
        # Result paths can expose fields of a privately imported layout, but
        # they never add its type name to the caller's visible declarations.
        for label, result in results.items():
            tag = self._record_tag(result.base)
            if not ModularCompiler._plain_value_type(result) or (tag not in available and tag not in self._layouts):
                continue
            available.add(f"{label}()={result.base}")
            if tag in self._layouts:
                pending.append(self._layouts[tag])
        # Carry reachable fields through private imports, without making the
        # nested types themselves visible as names in this importing group.
        seen: set[str] = set()
        while pending:
            layout = pending.pop()
            tag = self._record_tag(layout.name)
            if tag in seen:
                continue
            seen.add(tag)
            for member in layout.fields:
                if not isinstance(member, ast.FieldDef):
                    return
                target = self._record_tag(member.type.base)
                available.add(f"{tag}.{member.name}={member.type.base}")
                if target in self._layouts:
                    pending.append(self._layouts[target])
        visible = tuple(sorted(available))
        mentions = self.package_mentions(own, visible)
        if mentions is None or not unavailable.isdisjoint(self._mentions.get(group, mentions)):
            return
        self.eligible.add(group)
        for decl in own:
            if isinstance(decl, StructDecl):
                self._layouts[self._record_tag(decl.name)] = decl
        if group not in self.records:
            self._mentions[group] = mentions
        self.package_owners[group] = ModularPackageOwner(self._inputs[group], visible, self._mentions[group])
        for dep in deps:
            if dep in self.stdlib or dep in mixed:
                self.package_owners[dep] = ModularPackageOwner(self._inputs[dep])
            if mixed.get(dep):
                self._proofs.live_templates(dep, self._by_group[dep], mixed[dep])
        if group not in self.records:
            return
        # Replay names for stdlib reachability without granting stdlib identity.
        for index, decl in enumerate(own):
            path = PrebuiltPackageSource(decl.source_file)
            if index == 0:
                path.mentions = self._mentions[group]
            decl.source_file = path

    @staticmethod
    def _scalar_prototype(decl: Any) -> bool:
        """A declaration with no hidden parameter, default expression or ownership dependency."""
        if (
            not isinstance(decl, FunctionDecl)
            or decl.body is not None
            or not decl.name
            or decl.name in ("main", "btrc_main")
            or decl.decorators
            or decl.is_ui
            or decl.requires_clauses
            or decl.ensures_clauses
            or ModularCompiler.declaration_needs_foreign_bodies(decl, True)
        ):
            return False
        result = decl.return_type
        return (
            ModularCompiler._plain_value_type(result)
            and (result.base == "void" or ModularCompiler._builtin_scalar(result))
            and all(
                p.default is None
                and not p.keep
                and not p.specialize
                and ModularCompiler._plain_value_type(p.type)
                and ModularCompiler._builtin_scalar(p.type)
                for p in decl.params
            )
        )

    @classmethod
    def _mixed_owner(cls, declarations: Sequence[Any], *, package: bool = False, bound: bool = False) -> bool:
        """Keep templates and external declarations live. Check ordinary wrappers separately."""
        ordinary = []
        templates = False
        prototypes = bound
        for decl in declarations:
            if isinstance(decl, ast.ImportDecl):
                continue
            if package and cls._scalar_prototype(decl) and decl.return_type.is_extern:
                prototypes = True
                continue
            if isinstance(decl, ClassDecl) and decl.generic_params:
                if decl.generic_value_params or decl.is_aspect or decl.decorators or decl.is_ui or decl.dsp_mode:
                    return False
                templates = True
            else:
                ordinary.append(decl)
        required: set[str] = set()
        # Admit exactly one kind of live supplier. A combined provider
        # would need proof of each template's native dependencies.
        if templates == prototypes:
            return False
        return not ordinary or (cls._owns_bodies(ordinary) and cls._elidable(ordinary, required) and not required)

    def select(self, declarations: Sequence[Any], prepared: Mapping[str, ModularPreparedInterface]) -> None:
        """Choose identical complete units with or without a writable cache."""
        by_group = self._by_group
        # A private application module may supply complete syntax to a
        # body reader. It never becomes a reusable semantic package owner.
        local: dict[str, list[Any]] = {}
        imported = self.body_imports(declarations) if self._context and prepared else set()
        check_packages = bool(self.package_keys)
        declared: set[str] = set(self.native_names)
        ambiguous: set[str] = set()
        for decl in declarations:
            origin = getattr(decl, "source_file", None)
            if check_packages:
                opaque_directive = isinstance(decl, PreprocessorDirective) and not (
                    isinstance(origin, CompilerStdlibSource)
                    and decl.text.startswith("#include <")
                    and decl.text.endswith(">")
                )
                if (
                    isinstance(decl, AnnotationDecl)
                    or opaque_directive
                    or (isinstance(decl, ClassDecl) and decl.is_aspect)
                ):
                    check_packages = False
                for name in ModularCompiler._declaration_symbol_names(decl):
                    if name in declared:
                        ambiguous.add(name)
                    declared.add(name)
            group = self.scan.groups.group_of(origin)
            # Keep every source declaration in an include group, even when
            # its files carry different origin stamps.
            if group in prepared and (
                group in imported or (group in self.wrapper_keys and group not in self.interfaces)
            ):
                local.setdefault(group, []).append(decl)
            if isinstance(origin, CompilerStdlibSource) or group in self.package_keys or group in self._native_suppliers:
                by_group.setdefault(group, []).append(decl)
        templates: dict[str, set[str]] = {}
        mixed: dict[str, set[str]] = {}
        # Only live template providers need to flow up the import graph.
        # Empty means fully closed. Absence means some input is unproven.
        providers: dict[str, set[str]] = {}
        remaining = ProgramInterface.MAX_SNAPSHOT_BYTES
        incomplete: list[str] = []
        # restore() can replace an owner with live syntax after the initial lookup.
        live: set[str] = set()
        if check_packages and self.records:
            live = self.package_keys.keys() - self.records.keys() - self._mixed_syntax
            self.scan.include_importers(live)
        for group in self.scan.topo_order:
            if group in self._native_suppliers:
                # The native rows and this source are always checked in the
                # importing program. Only ordinary callers may elide bodies.
                own = by_group.setdefault(group, [])
                if group in self._inputs and self._mixed_owner(own, bound=True):
                    mixed[group] = set()
                continue
            native = group in self.scan.native_digests and group in self._native_scopes
            if group not in by_group and not native:
                continue
            own = by_group.get(group, ())
            if group in self.package_keys:
                if group not in self.interfaces and group not in self.records and group in prepared:
                    remaining = self.retain_syntax(self.scan, group, own, self.pending_interfaces, remaining)
                if check_packages and (group in prepared or group in self.records):
                    self._select_package(group, own, ambiguous, live, mixed)
                continue
            if not self._sdk_syntax(group):
                continue
            if own and group not in self.interfaces and group in prepared:
                if group in self.candidates and self._complete(own):
                    self.pending_interfaces[group] = prepared[group].btri
                else:
                    incomplete.append(group)
            # The wrapper can have complete syntax even if its native
            # dependencies cannot establish a semantic proof for callers.
            if self._require_reachability or (group not in self.candidates and not native):
                continue
            # Check records in declaration order. Helpers may use these and
            # direct imports, never the private layouts behind another owner.
            value_group = ModularCompiler.value_group(own)
            direct_layouts = self._direct_layouts(group)
            linked: set[str] = set()
            covered = True
            for dep in self.scan.outgoing[group]:
                if dep == group:
                    continue
                if dep not in providers:
                    covered = False
                    break
                linked.update(providers[dep])
            if native:
                # The binding and any wrappers are always analyzed. A plain
                # supplier can participate in a caller proof only behind its
                # exact native scope, never by lending its own checked bodies.
                required: set[str] = set()
                if covered and (not own or (self._owns_bodies(own) and self._elidable(own, required) and not required)):
                    linked.add(group)
                    providers[group] = linked
                continue
            if not self._owns_bodies(own, direct_layouts if value_group else None):
                if covered and self._mixed_owner(own):
                    linked.add(group)
                    providers[group] = linked
                continue
            if not covered:
                # Preserve exact-source hits for broader graphs. Without
                # provenance they cannot participate in a historical lookup.
                reached = self.scan.reached[group]
                if not reached <= self.stdlib:
                    continue
                linked = reached - {group} - self.eligible
            if group not in self.records:
                names: set[str] = set()
                if linked:
                    StdlibReachability.mentioned_names(list(own), names)
                self._mentions[group] = tuple(sorted(names))
            mentions = self._mentions[group]
            # A formerly closed caller has no template mention inventory.
            # A fresh proof must also match the full generic bodies, imports
            # and current effects of every live owner before publication.
            replayable = covered and (not linked or bool(mentions))
            if not replayable and group in self._provisional:
                continue
            required_classes: set[str] = set()
            if self._elidable(
                own, required_classes, package_seed=value_group, sdk_layouts=direct_layouts
            ) and self._direct_types(group, required_classes):
                for dep in linked:
                    if dep not in templates:
                        templates[dep] = self._template_names(by_group.get(dep, ()))
                if all(templates[dep].isdisjoint(mentions) for dep in linked):
                    self.eligible.add(group)
                    if value_group:
                        layouts: set[str] = set()
                        for decl in own:
                            if not isinstance(decl, StructDecl):
                                continue
                            layouts.add(decl.name)
                            if decl.name not in ambiguous:
                                self._layouts[self._record_tag(decl.name)] = decl
                        if layouts:
                            self._stdlib_layouts[group] = layouts
                    if replayable:
                        providers[group] = linked
                        self._replayable_stdlib.add(group)
            # Emit every ordinary owner in full even when it must be analyzed
            # live. Its importers cannot change the set of methods it supplies.
            for index, decl in enumerate(own):
                decl.source_file = PrebuiltStdlibSource(decl.source_file)
                if index == 0:
                    decl.source_file.mentions = mentions
                CompilerStdlibSource.stamp_nested(decl)

        # Mixed and native groups cannot lend checked bodies to another application.
        # Keep the original syntax before analysis prunes ordinary methods or
        # specializes templates. Give package snapshots first use of the budget.
        for group in incomplete:
            if not remaining:
                break
            if group not in self.eligible:
                remaining = self.retain_syntax(self.scan, group, by_group[group], self.pending_interfaces, remaining)
        # A checked owner also needs an unmodified syntax tree if a caller
        # verifies its body. Give these extra copies the remaining budget.
        for group in incomplete:
            if not remaining:
                break
            if group in self.eligible and group in self._required_bodies(declarations):
                remaining = self.retain_syntax(self.scan, group, by_group[group], self.pending_interfaces, remaining)
        for group in self.scan.topo_order:
            if not remaining or not local:
                break
            if group in local:
                remaining = self.retain_syntax(self.scan, group, local[group], self.pending_local, remaining)

    def verify(self, analyzed: AnalyzedProgram, prepared: Mapping[str, ModularPreparedInterface]) -> bool:
        """Verify fresh dependency facts before any speculative result can enter the unit store."""
        actual = dict(self.records)
        stale: set[str] = set()
        verified: dict[str, str] = {}
        self._verified_stdlib_keys.clear()
        needed = set(self.records)
        self.scan.include_dependencies(needed)
        for dep in self.scan.topo_order:
            if dep not in needed or dep in actual:
                continue
            if dep not in prepared:
                return False
            items = self._by_group.get(dep, ())
            summary = ModularPreparedSummary.prepare(items, analyzed)
            self.verified_summaries[dep] = summary
            if dep in self.eligible and (dep in self.package_keys or ModularCompiler.value_group(items)):
                # All suppliers precede this owner. Bind its fresh entries to
                # their current layouts, including private imported records.
                rec, header, _, _ = ModularCompiler.build_group_record(
                    dep, self.scan, items, analyzed, self._source, prepared[dep], summary
                )
                standalone = (
                    len(items) == 1 and isinstance(items[0], FunctionDecl) and not self.scan.outgoing[dep] - {dep}
                )
                if rec.entry_shape and not standalone:
                    ModularCompiler._record_uses(rec, items, header, self.scan, actual)
                actual[dep] = rec
                continue
            actual[dep] = ModularGroupRecord(
                group=dep,
                source_digest=self.scan.source_digests[dep],
                interface_content_hash=prepared[dep].interface_content_hash,
                btrs_digest=summary.digest,
                native_digest=self.scan.native_digests.get(dep, ""),
            )
        self._proofs.include_closure(needed, actual)
        for group in self.scan.topo_order:
            if group not in needed:
                continue
            # Carry rejection through live intermediates as well as cached owners.
            direct = self.scan.outgoing[group]
            if not stale.isdisjoint(direct):
                stale.add(group)
                continue
            if group not in self.records:
                continue
            expected = self._analysis_keys[group]
            receipt = self._provisional.get(group, self._inputs[group])
            if group in self.stdlib:
                self._proofs.bind_entries(self.records[group])
            if group in self.package_keys:
                key = self._proofs.package_key(self.records[group], receipt)
            elif self._sealed_key(expected):
                key = expected[3:67]
                if self._proofs.stdlib_key(group, receipt, key) != expected:
                    stale.add(group)
                    continue
                expected = key
            else:
                key = ModularCompiler.group_analysis_key(self._context, group, self.scan, actual, False, "")
            if not key or key != expected:
                stale.add(group)
            elif group in self.stdlib and all(dep == group or dep in verified for dep in direct):
                # Fresh dependencies have summaries here but may acquire an
                # entry index by publication. Only closed owners have the
                # same inputs in both passes.
                verified[group] = key
        if not stale:
            self._verified_stdlib_keys = verified
            return True
        # Only carry identities across attempts. The next analyzer needs
        # fresh ASTs and must check the receipts again against its own facts.
        # A sibling may have proved its reads against the same edited leaf.
        # Keep only its verified receipt, never its AST or a mutable locator.
        self.retry_receipts = {
            group: receipt
            for group, receipt in self._provisional.items()
            if group in self.package_keys and group in self.records and group not in stale
        }
        self.retry_groups = (
            frozenset(self.interfaces) | (frozenset(self.records) - stale) | frozenset(self._provisional)
        )
        return False

    def verified_key(self, group: str, context: str) -> str:
        return self._verified_stdlib_keys.get(group, "") if self._context == context else ""

    @staticmethod
    def _sealed_key(key: str) -> bool:
        return len(key) == 131 and key.startswith(("s1:", "s2:"))

    def index_packages(self, source: ResolvedSource, context: str) -> None:
        """Cache exported modules and their private imports across entry points."""
        scan = self.scan
        root = scan.groups.group_of(source.root_source_path)
        if source.native_plan.bindings and source.native_cache_identity and scan.native_digests:
            self.package_native_context = self._native_context(scan, source.native_cache_identity)
            if self.package_native_context:
                self._binding_identity = source.native_cache_identity
                for group in scan.native_digests:
                    if group != root and group not in self.stdlib:
                        self.wrapper_keys[group] = self.package_key(scan, context, group)
        if not source.exported_package_files:
            return
        included: set[str] = set()
        for group in scan.topo_order:
            if group == root or group in self.stdlib:
                continue
            if not source.exported_package_files.isdisjoint(scan.files_by_group[group]):
                included.add(group)
        scan.include_dependencies(included)
        for group in scan.topo_order:
            if group in included and group != root and group not in self.stdlib and group not in scan.native_digests:
                self.package_keys[group] = self.package_key(scan, context, group)
        if self._require_reachability or not self.package_keys:
            return
        if source.native_declarations or scan.native_digests or source.native_plan.bindings:
            if not self.package_native_context:
                return
            duplicates: set[str] = set()
            for decl in source.native_declarations:
                for name in ModularCompiler._declaration_symbol_names(decl):
                    if name in self.native_names:
                        duplicates.add(name)
                    self.native_names.add(name)
            wrappers = included.intersection(self.wrapper_keys)
            if wrappers:
                imported = ModularNativeIndex(source, scan)
                for group in wrappers:
                    names = imported.binding_functions(group, duplicates)
                    if names is not None:
                        self._native_suppliers[group] = names
        self.package_exports = source.exported_package_files

    @staticmethod
    def _native_context(scan: ModularGroupScan, identity: str) -> str:
        # Generated declarations coalesce across the program, so keep the
        # complete reader, binding responses and group assignment here.
        # Wrapper source enters only its own package or SDK receipt and
        # propagates through imports. Native owners are always analyzed.
        if not identity or not scan.native_digests.keys() <= scan.source_digests.keys():
            return ""
        stamp = ModularTextWriter()
        stamp.write_str("package-bindings-v2")
        stamp.write_str(identity)
        for group, digest in sorted(scan.native_digests.items()):
            stamp.write_str(group)
            stamp.write_str(digest)
        return ModularTextWriter.sha256_text(stamp.finish())

    @classmethod
    def _package_receipt(
        cls,
        scan: ModularGroupScan,
        group: str,
        syntax_key: str,
        exports: frozenset[str],
        inputs: Mapping[str, str],
        native_context: str,
        previous: Mapping[str, str] | None = None,
    ) -> str:
        # The syntax key carries the full DSP context even when a closed
        # stdlib dependency uses a portable key. An export changes diagnostics.
        deps = sorted(scan.outgoing[group] - {group})
        if any(dep not in inputs for dep in deps):
            return ""
        stamp = ModularTextWriter()
        stamp.write_str(syntax_key)
        stamp.write_strings(sorted(exports.intersection(scan.files_by_group[group])))
        stamp.write_strings([previous.get(dep, inputs[dep]) if previous else inputs[dep] for dep in deps])
        if native_context:
            stamp.write_str(native_context)
        return ProgramInterface.cache_key(cls.PACKAGE_OWNER_KIND, group, stamp.finish())

    def _sdk_supplier_key(self, group: str) -> str:
        """Identify one SDK supplier apart from its own source. Its imports remain exact."""
        deps = sorted(self.scan.outgoing[group] - {group})
        stamp = self.scan.import_edge_digests[group] + "".join(self._inputs[dep] for dep in deps)
        return ProgramInterface.cache_key("stdlib-package-supplier-v1:" + self._context, group, stamp)

    def _previous_package(self, store: ModuleUnitStore, group: str, input_path: str | None) -> str:
        """Reconstruct the previous package receipt without borrowing the edited supplier's body."""
        previous: dict[str, str] = {}
        for dep in self.scan.outgoing[group]:
            if dep == group:
                continue
            if dep in self._provisional:
                previous[dep] = self._provisional[dep]
            elif dep in self.candidates:
                if dep not in self._sdk_history:
                    try:
                        prior = ProgramInterface.cached_input(
                            store, self._sdk_supplier_key(dep), self.PACKAGE_CALLER_KIND, input_path
                        )
                    except ValueError, OSError:
                        prior = ""
                    self._sdk_history[dep] = prior if prior and all(c in "0123456789abcdef" for c in prior) else ""
                prior = self._sdk_history[dep]
                if prior and prior != self._inputs[dep]:
                    previous[dep] = prior
        if not previous:
            return ""
        return self._package_receipt(
            self.scan,
            group,
            self.package_keys[group],
            self.package_exports,
            self._inputs,
            self.package_native_context,
            previous,
        )

    def _caller_key(self, group: str) -> str:
        """Locate a prior caller, never a proof that its dependencies still match."""
        scan = self.scan
        if group not in self._inputs:
            return ""
        if group in self.stdlib:
            if not (scan.outgoing[group] - {group}):
                return ""
            # A locator outlives a dependency body only. The sealed proof
            # checks every transitive edge, interface and effect on replay.
            stamp = scan.source_digests[group] + scan.import_edge_digests[group]
            if group in self._native_scopes:
                stamp += self._native_scopes[group]
            return ProgramInterface.cache_key("stdlib-caller-v1:" + self._context, group, stamp)
        if not (scan.outgoing[group] - self.stdlib - {group}):
            return ""
        # Exact hits need no locator. On a miss, extend the shared prefix
        # just through this owner. Ignore ordinary dependency bodies here
        # while binding edges, exports and exact stdlib receipts.
        while group not in self._caller_scopes and self._scope_cursor < len(scan.topo_order):
            dep = scan.topo_order[self._scope_cursor]
            self._scope_cursor += 1
            if dep not in self._inputs:
                continue
            if dep in self.stdlib:
                self._caller_scopes[dep] = self._inputs[dep]
            else:
                self._caller_scopes[dep] = self._package_receipt(
                    scan, dep, scan.import_edge_digests[dep], self.package_exports, self._caller_scopes, ""
                )
        if not self._caller_scopes.get(group):
            return ""
        stamp = ModularTextWriter()
        stamp.write_str(self.package_keys[group])
        stamp.write_str(self.package_native_context)
        stamp.write_str(self._caller_scopes[group])
        return ProgramInterface.cache_key(self.PACKAGE_CALLER_KIND, group, stamp.finish())

    @classmethod
    def package_key(cls, scan: ModularGroupScan, context: str, group: str, digest: str = "") -> str:
        stamp = (digest or scan.source_digests[group]) + scan.import_edge_digests[group]
        if group in scan.native_digests:
            # The checked response covers target, reader, policy and included
            # headers. Coalescing with sibling bindings is always done live.
            stamp += ":binding:" + scan.native_digests[group]
        return ProgramInterface.cache_key(cls.PACKAGE_KIND + ":" + context, group, stamp)

    def has_package_syntax(self, group: str) -> bool:
        return group in self.package_keys or group in self.wrapper_keys

    def _sdk_syntax(self, group: str) -> bool:
        # Generated declarations are attached after restoring source syntax.
        # Only a completed binding projection can authorize a wrapper hit.
        return group in self.candidates or bool(
            self.package_native_context and group in self.stdlib and group in self.scan.native_digests
        )

    def _interface_key(self, group: str, context: str = "") -> str:
        # A complete, pre-analysis interface is syntax only. The importing
        # program still runs visibility, specialization, analysis and lowering.
        if group in self.package_keys:
            return self.package_keys[group]
        if group in self.wrapper_keys:
            return self.wrapper_keys[group]
        stamp = self.scan.source_digests[group]
        if group in self.scan.native_digests:
            # Each module already binds its reader, target flags, policy and
            # checked header response. Sibling projections are applied live.
            stamp += ":binding:" + self.scan.native_digests[group] + self.scan.import_edge_digests[group]
        return ProgramInterface.cache_key(self.INTERFACE_KIND + ":" + (context or self._context), group, stamp)

    def retain_missing_syntax(
        self, group: str, decls: Sequence[Any], context: str, snapshots: ModularSyntaxSnapshots, remaining: int
    ) -> int:
        """An edit can introduce the first reader of an otherwise sealed SDK body."""
        if not remaining or group not in self.stdlib or not snapshots.accepts(self.scan, group):
            return remaining
        key = self._interface_key(group, context)
        if key in snapshots.verified or key in snapshots.pending:
            return remaining
        remaining = self.retain_syntax(self.scan, group, decls, self.pending_interfaces, remaining)
        if group in self.pending_interfaces:
            snapshots.pending[key] = self.pending_interfaces[group]
        return remaining

    @classmethod
    def retain_package(
        cls,
        scan: ModularGroupScan,
        group: str,
        decls: Sequence[Any],
        context: str,
        snapshots: ModularSyntaxSnapshots,
        pending: dict[str, bytes],
        remaining: int,
    ) -> int:
        """Serialize a newly required import once, before the analyzer mutates its nodes."""
        if not remaining or not snapshots.accepts(scan, group):
            return remaining
        key = cls.package_key(scan, context, group)
        if key in snapshots.pending or key in snapshots.verified:
            return remaining
        remaining = cls.retain_syntax(scan, group, decls, pending, remaining)
        if group in pending:
            snapshots.pending[key] = pending[group]
        return remaining

    @classmethod
    def read_interface(
        cls,
        store: ModuleUnitStore,
        scan: ModularGroupScan,
        group: str,
        key: str,
        kind: str,
        input_path: str | None,
        snapshots: ModularSyntaxSnapshots | None = None,
        *,
        allow_store: bool = True,
    ) -> list[Any] | None:
        """Read complete syntax into a fresh tree with this program's line numbers."""
        if snapshots is not None and key in snapshots.verified:
            return snapshots.verified[key].decode_all()
        data = snapshots.pending.get(key) if snapshots is not None else None
        if data is None:
            if not allow_store:
                return None
            digest = ProgramInterface.cached_input(store, key, kind, input_path)
            if not digest:
                return None
            index = scan.interface_reads.read(store, group, digest, input_path, remember=snapshots is not None)
        else:
            index = InterfaceIndex(data, line_map=scan.line_numbers.merged(group))
        markers: dict[int, str] = {}
        decls = index.decode_all(markers)
        if markers or not cls._complete(decls, full_bodies=True):
            return None
        if snapshots is not None:
            snapshots.verified[key] = index
            snapshots.pending.pop(key, None)
        return decls

    def prepare(
        self,
        store: ModuleUnitStore,
        context: str,
        input_path: str | None,
        reuse: bool,
        retry_groups: frozenset[str] = frozenset(),
        retry_receipts: Mapping[str, str] | None = None,
    ) -> None:
        """Compute publication keys even on a source retry that replaces a stale record."""
        self._context = context
        self._store, self._input_path = store, input_path
        scan = self.scan
        restored: set[str] = set()
        for group in scan.topo_order:
            # Bind the entire conditioned source graph before opening a body
            # receipt. Semantic facts are checked separately after analysis.
            if not self._require_reachability and group in self.stdlib:
                deps = sorted(scan.outgoing[group] - {group})
                if group in scan.native_digests and not self.package_native_context:
                    continue
                if all(dep in self.stdlib and dep in self._inputs for dep in deps):
                    graph = (
                        scan.import_edge_digests[group]
                        + scan.native_digests.get(group, "")
                        + "".join(self._inputs[dep] for dep in deps)
                    )
                    self._inputs[group] = ProgramInterface.cache_key(
                        self.KIND + ":" + context, group, scan.source_digests[group] + graph
                    )
                    if group in scan.native_digests:
                        # A private edit to the live wrapper can change the
                        # exact input above without invalidating its callers.
                        # Keep its imports and the complete binding selection
                        # (including coalesced resources and callbacks) exact.
                        # verify() checks fresh wrapper signatures and effects.
                        self._native_scopes[group] = ProgramInterface.cache_key(
                            "stdlib-binding-scope-v1:" + context, group, self._binding_identity + graph
                        )
                    elif self._native_scopes:
                        scopes = [self._native_scopes[dep] for dep in deps if dep in self._native_scopes]
                        if scopes:
                            self._native_scopes[group] = (
                                scopes[0] if len(scopes) == 1 else ModularTextWriter.sha256_text("".join(scopes))
                            )
            package = group in self.package_keys
            if not self._require_reachability and (package or group in self._native_suppliers) and self.package_exports:
                receipt = self._package_receipt(
                    scan,
                    group,
                    self.package_keys[group] if package else self.wrapper_keys[group],
                    self.package_exports,
                    self._inputs,
                    self.package_native_context,
                )
                if receipt:
                    self._inputs[group] = receipt
                    if not package:
                        # A lookup hint only. select() proves the current
                        # wrapper and verify() checks its fresh effects.
                        restored.add(group)
            if not reuse and group not in retry_groups:
                continue
            ready = not package or all(
                dep == group or dep in self.stdlib or dep in restored for dep in scan.outgoing[group]
            )
            if package or group in self.candidates:
                try:
                    self._load_group(store, group, ready, reuse, retry_receipts)
                except ValueError, OSError, RecursionError, OverflowError:
                    # A damaged owner does not invalidate its independent siblings.
                    pass
            if group not in self.records and (self.has_package_syntax(group) or self._sdk_syntax(group)):
                self._try_interface(group)
            if not package or not ready:
                continue
            if group in self.records:
                restored.add(group)
            elif (
                group in self._inputs
                and group in self.interfaces
                and self._mixed_owner(self.interfaces[group], package=True)
            ):
                # Open only the caller lookup. The provider remains live,
                # and select() must prove its actual use in this program.
                self._mixed_syntax.add(group)
                restored.add(group)
        # A checked owner may still need its complete syntax in restore().
        if not self.records:
            scan.interface_reads.clear()

    def _load_group(
        self,
        store: ModuleUnitStore,
        group: str,
        ready: bool,
        reuse: bool,
        retry_receipts: Mapping[str, str] | None,
    ) -> None:
        scan, input_path = self.scan, self._input_path
        package = group in self.package_keys
        receipt = self._inputs.get(group)
        if not receipt:
            return
        payload = store.load_module_unit(receipt, input_path) if ready else None
        if not reuse and package and payload is None and retry_receipts and group in retry_receipts:
            receipt = retry_receipts[group]
            payload = store.load_module_unit(receipt, input_path)
        if reuse and package and ready and payload is None:
            previous = self._previous_package(store, group, input_path)
            if previous and previous != receipt:
                payload = store.load_module_unit(previous, input_path)
                if payload is not None:
                    receipt = previous
        if reuse and payload is None and (caller := self._caller_key(group)):
            try:
                prior = ProgramInterface.cached_input(store, caller, self.PACKAGE_CALLER_KIND, input_path)
            except ValueError, OSError:
                prior = None
            if prior and prior != receipt and all(c in "0123456789abcdef" for c in prior):
                receipt = prior
                payload = store.load_module_unit(receipt, input_path)
        kind = self.PACKAGE_OWNER_KIND if package else self.KIND
        if not payload or payload[0] != kind or len(payload[1]) <= 128:
            return
        text = payload[1][128:]
        if payload[1][:128] != ProgramInterface.input_receipt(receipt, ModularTextWriter.sha256_text(text)):
            return
        reader = ModularTextReader(text)
        key = reader.read_str()
        if not package and receipt != self._inputs[group] and not self._sealed_key(key):
            return
        # Match the canonical decimal spelling before it can control a loop.
        count = reader.read_str()
        shards = next((n for n in range(1, ModuleUnitCompiler.MAX_GROUP_SHARDS + 1) if str(n) == count), 0)
        if not shards:
            return
        mentions = reader.read_strings()
        record = ModularGroupRecord.read_from(reader)
        if (
            record is None
            or not reader.at_end()
            or not key
            or record.group != group
            or record.source_digest != scan.source_digests[group]
            or not self._shareable(record, package)
        ):
            return
        markers: dict[int, str] = {}
        index = scan.interface_reads.read(store, group, record.btri_digest, input_path)
        decls = index.decode_all(markers)
        summaries = SummaryFile.read(
            ProgramInterface.load_binary(
                store,
                ModularGroupRecord.BTRS_KIND,
                "group:" + group,
                record.btrs_digest,
                ProgramInterface.MAX_SNAPSHOT_BYTES,
                input_path,
            )
        )
        # Data-only owners have a single shard. A mixed owner must still
        # account for every elided callable and its effect summary.
        value_group = ModularCompiler.value_group(decls)
        data_only = value_group and not any(isinstance(decl, FunctionDecl) for decl in decls)
        layouts = (
            ModularCompiler.imported_layouts(group, scan, self.records, decls)
            if package or value_group
            else None
        )
        if (
            (value_group and not record.entry_shape)
            or shards > (1 if data_only else len(markers))
            or len(summaries) != len(markers)
            or not self._owns_bodies(decls, layouts)
            # select() checks imported classes and layouts against the resolved graph.
            or not self._elidable(decls, set(), package_seed=package or value_group)
        ):
            return
        self.records[group] = record
        if receipt != self._inputs[group]:
            self._provisional[group] = receipt
        self.shards[group] = shards
        self._analysis_keys[group] = key
        self._mentions[group] = tuple(mentions)
        self._bodies[group] = (decls, markers, summaries)

    def _try_interface(self, group: str) -> bool:
        if self._store is None:
            return False
        kind = self.PACKAGE_KIND if self.has_package_syntax(group) else self.INTERFACE_KIND
        try:
            decls = self.read_interface(
                self._store, self.scan, group, self._interface_key(group), kind, self._input_path
            )
        except ValueError, OSError, RecursionError, OverflowError:
            return False
        if decls is None:
            return False
        self.interfaces[group] = decls
        if self.has_package_syntax(group):
            self.package_hits += 1
        return True

    def body_imports(self, declarations: Sequence[Any]) -> set[str]:
        """Only the actual imports a body-reading callable can reach."""
        result = set()
        for reader in self._required_bodies(declarations):
            for dep in self.scan.outgoing[reader]:
                if (
                    dep != reader
                    and dep not in self.stdlib
                    and dep not in self.scan.native_digests
                    and dep not in self.package_keys
                ):
                    result.add(dep)
        return result

    def _required_bodies(self, declarations: Sequence[Any]) -> set[str]:
        """One import closure drives both the live read and the matching syntax publication."""
        if self._body_dependencies is not None:
            return self._body_dependencies
        source = self._source
        invocations = self.scan.invocation_users(source)
        readers: set[str] = set()
        for decl in declarations:
            direct = ModularCompiler.declaration_needs_foreign_bodies(decl)
            if not direct and not (invocations and ModularCompiler.declaration_needs_foreign_bodies(decl, True)):
                continue
            pos = self.scan.source_map.map_line(decl.line)
            owner = self.scan.group_of_file.get(pos[0]) if pos else None
            if not owner or isinstance(decl, AnnotationDecl):
                readers.update(self.scan.topo_order)
                break
            if direct or "" in invocations or owner in invocations:
                readers.add(owner)
        self.scan.include_dependencies(readers)
        self._body_dependencies = readers
        return readers

    def restore(self, program: Program, source: ResolvedSource, filename: str) -> None:
        """Give effect checks real bodies only in the groups they can inspect."""
        for decls in self.interfaces.values():
            program.declarations.extend(decls)
        required: set[str] = set()
        # Unknown syntax-only suppliers can hide state or foreign body reads.
        syntax_only = (self.interfaces.keys() & self.package_keys.keys()) - self._mixed_syntax
        if syntax_only and self._provisional:
            self.scan.include_importers(syntax_only)
            required.update(self._provisional.keys() & syntax_only)
        if self.records:
            required.update(self._required_bodies(program.declarations))
        # A restored body replaces its provisional proof. No caller can
        # continue to rely on that supplier's old receipt.
        displaced = required & self._provisional.keys()
        if displaced:
            self.scan.include_importers(displaced)
            required.update(displaced & self._provisional.keys())
        for group, (decls, markers, summaries) in self._bodies.items():
            if group in required:
                if self._try_interface(group):
                    program.declarations.extend(self.interfaces[group])
                else:
                    parsed = ModularCompiler._parse_single_group(group, source, self.scan, filename)
                    program.declarations.extend(parsed.declarations)
                del self.records[group]
                del self.shards[group]
                self._provisional.pop(group, None)
                continue
            program.declarations.extend(decls)
            self.elided.update(markers)
            self.effects.add(summaries)
        self.scan.interface_reads.clear()
        program.declarations.sort(key=lambda declaration: declaration.line)

    def remaining_source(self) -> str | None:
        if not self.records and not self.interfaces:
            return None
        lines = self.scan.user_lines.copy()
        for group in self.records.keys() | self.interfaces.keys():
            for start, end in self.scan.line_spans_by_group[group]:
                lines[start:end] = [""] * (end - start)
        return "\n".join(lines)

    @staticmethod
    def publish_interface(
        store: ModuleUnitStore, group: str, data: bytes, receipt: str, kind: str, input_path: str | None
    ) -> None:
        digest = ProgramInterface.store_binary(store, ModularGroupRecord.BTRI_KIND, "group:" + group, data, input_path)
        store.store_module_unit(receipt, kind, ProgramInterface.input_receipt(receipt, digest), input_path)

    def publish(
        self,
        store: ModuleUnitStore,
        record: ModularGroupRecord,
        records: Mapping[str, ModularGroupRecord],
        input_path: str | None,
        shards: int,
        context: str,
        analysis_key: str,
    ) -> None:
        if self._context and record.group in self.pending_interfaces:
            receipt = self._interface_key(record.group)
            kind = self.PACKAGE_KIND if record.group in self.package_keys else self.INTERFACE_KIND
            data = self.pending_interfaces[record.group]
            self.publish_interface(store, record.group, data, receipt, kind, input_path)
        if record.group in self.pending_local:
            receipt = self.package_key(self.scan, context, record.group)
            self.publish_interface(
                store, record.group, self.pending_local[record.group], receipt, self.PACKAGE_KIND, input_path
            )
        if record.group not in self.eligible or record.group not in self._inputs:
            return
        if record.group in self.stdlib:
            self._proofs.bind_entries(record)
        if record.group in self.records and record.group not in self._provisional:
            return
        if not self._publishing_owners:
            self._proofs.include(self.eligible & self._inputs.keys(), records)
            self._publishing_owners = True
        if record.group in self.package_keys:
            owner = self.package_owners[record.group]
            published = self.publish_owner(
                store,
                record,
                shards,
                owner,
                input_path,
                self._proofs.package_key(record, owner.receipt),
                package=True,
                caller=self._caller_key(record.group),
            )
            # Publish each supplier once, and only for real package
            # consumers. An unrelated SDK build cannot displace this hint.
            if not published:
                return
            for dep in self.scan.outgoing[record.group]:
                if dep not in self.candidates or dep not in self.eligible or not self._shareable(records[dep], False):
                    continue
                receipt = self._inputs[dep]
                if self._sdk_history.get(dep) != receipt:
                    supplier = self._sdk_supplier_key(dep)
                    store.store_module_unit(
                        supplier, self.PACKAGE_CALLER_KIND, ProgramInterface.input_receipt(supplier, receipt), input_path
                    )
                    self._sdk_history[dep] = receipt
        else:
            owner = ModularPackageOwner(self._inputs[record.group], (), self._mentions[record.group])
            stdlib_key = analysis_key if self._context == context else ""
            if not stdlib_key:
                stdlib_key = ModularCompiler.group_analysis_key(
                    self._context, record.group, self.scan, records, False, ""
                )
            key = self._proofs.stdlib_key(record.group, owner.receipt, stdlib_key)
            caller = (
                self._caller_key(record.group) if record.group in self._replayable_stdlib and self._sealed_key(key) else ""
            )
            self.publish_owner(store, record, shards, owner, input_path, key, package=False, caller=caller)

    @classmethod
    def publish_owner(
        cls,
        store: ModuleUnitStore,
        record: ModularGroupRecord,
        shards: int,
        owner: ModularPackageOwner,
        input_path: str | None,
        key: str,
        *,
        package: bool,
        caller: str = "",
    ) -> bool:
        if not 1 <= shards <= ModuleUnitCompiler.MAX_GROUP_SHARDS:
            return False
        if not key or not cls._shareable(record, package=package):
            return False
        receipt = owner.receipt
        writer = ModularTextWriter()
        writer.write_str(key)
        writer.write_str(str(shards))
        writer.write_strings(owner.mentions)
        record.write_to(writer)
        text = writer.finish()
        bound = ProgramInterface.input_receipt(receipt, ModularTextWriter.sha256_text(text))
        kind = cls.PACKAGE_OWNER_KIND if package else cls.KIND
        store.store_module_unit(receipt, kind, bound + text, input_path)
        if caller:
            store.store_module_unit(
                caller, cls.PACKAGE_CALLER_KIND, ProgramInterface.input_receipt(caller, receipt), input_path
            )
        return True

    @classmethod
    def refresh_owners(
        cls,
        generation: ModularGenerationRecord,
        scan: ModularGroupScan,
        context: str,
        exports: frozenset[str],
        previous: Mapping[str, ModularGroupRecord],
        records: Mapping[str, ModularGroupRecord],
        changed: Mapping[str, tuple[str, ...]],
        wrappers: set[str],
    ) -> dict[str, ModularPackageOwner]:
        """Rebind checked owners only while the original declaration inventory still holds."""
        owners = generation.package_owners
        if not owners:
            return {}
        # An unrelated private edit can keep the original visibility check.
        # Every change inside a shared package needs a checked replacement.
        if not owners.keys() <= scan.outgoing.keys():
            owners.clear()
            return {}
        unchecked: set[str] = set()
        for group in scan.topo_order:
            if not unchecked.isdisjoint(scan.outgoing[group]):
                if group in owners:
                    owners.clear()
                    return {}
                unchecked.add(group)
            before = previous.get(group)
            if before is None or before.native_digest != scan.native_digests.get(group, ""):
                owners.clear()
                return {}
            if before.source_digest == scan.source_digests[group] or group in changed:
                continue
            record = records.get(group)
            if (
                record is None
                or before.interface_content_hash != record.interface_content_hash
                or before.header_hash != record.header_hash
                or before.btrs_digest != record.btrs_digest
                or before.symbol_names != record.symbol_names
                or before.preproc_texts
                or record.preproc_texts
                or (group in owners and group not in wrappers)
            ):
                owners.clear()
                return {}
            if group not in wrappers:
                unchecked.add(group)
        if not changed and not wrappers:
            return {}
        prior = {group: owner.receipt for group, owner in owners.items()}
        current = prior.copy()
        native_context = cls._native_context(scan, generation.native_identity)
        if scan.native_digests and not native_context:
            owners.clear()
            return {}
        pending: dict[str, ModularPackageOwner] = {}
        for group in scan.topo_order:
            owner = owners.get(group)
            wrapper = group in wrappers
            if owner is None or not (owner.available or wrapper):
                continue
            before, record = previous[group], records.get(group)
            old_key = cls.package_key(scan, context, group, before.source_digest)
            if (
                record is None
                or record.source_digest != scan.source_digests[group]
                or record.native_digest != before.native_digest
                or (wrapper and (owner.available or not record.native_digest))
                or (not wrapper and not cls._shareable(record, package=True))
                or record.entry_shape != before.entry_shape
                or cls._package_receipt(scan, group, old_key, exports, prior, native_context) != owner.receipt
            ):
                owners.clear()
                return {}
            # Rebind an unchanged caller after a checked dependency changes.
            # Its exact analysis key already passed the regular incremental lookup.
            key = cls.package_key(scan, context, group)
            receipt = cls._package_receipt(scan, group, key, exports, current, native_context)
            if receipt != owner.receipt:
                current[group] = receipt
                if wrapper:
                    # Only the dependency receipt moves. The live supplier
                    # never publishes a replayable semantic record.
                    owners[group] = ModularPackageOwner(receipt)
                else:
                    pending[group] = ModularPackageOwner(receipt, owner.available, changed.get(group, owner.mentions))
        owners.update(pending)
        return pending


class ModularCompiler:
    """Orchestrates M2 modular compilation: cache persistence, bottom-up DAG analysis, and scoped lowering."""

    @staticmethod
    def _declaration_symbol_names(declaration: Any) -> list[str]:
        names: list[str] = []
        if isinstance(declaration, TypedefDecl):
            if declaration.alias:
                names.append(declaration.alias)
        elif isinstance(declaration, EnumDecl):
            if declaration.name:
                names.append(declaration.name)
            for val in declaration.values:
                if val.name:
                    names.append(val.name)
        elif isinstance(declaration, RichEnumDecl):
            if declaration.name:
                names.append(declaration.name)
            for var in declaration.variants:
                if var.name:
                    names.append(var.name)
        else:
            name = getattr(declaration, "name", "")
            if isinstance(name, str) and name:
                names.append(name)
        return names

    @staticmethod
    def _group_type_name(declaration: Any) -> str:
        if isinstance(declaration, (ClassDecl, InterfaceDecl)) and declaration.generic_params:
            return ""
        if isinstance(declaration, (ClassDecl, InterfaceDecl, StructDecl, EnumDecl, RichEnumDecl)):
            return declaration.name
        if isinstance(declaration, TypedefDecl):
            return declaration.alias
        return ""

    @staticmethod
    def _same_type_arguments(
        prior: ModularGroupRecord,
        current: ModularGroupRecord,
        arguments: Mapping[str, str],
        declarations: Sequence[Any],
        hashes: Sequence[str],
    ) -> bool:
        """Prove that an edit outside the instance's type closure leaves every argument unchanged."""
        if (
            not arguments
            or len(declarations) != len(hashes)
            or prior.type_names != current.type_names
            or prior.type_files != current.type_files
            or prior.symbol_names != current.symbol_names
            or prior.native_digest != current.native_digest
            or prior.header_hash != prior.interface_content_hash
            or current.header_hash != current.interface_content_hash
        ):
            return False
        # Use the same declaration digests as the whole-program instance
        # store. Synthetic and multiply declared types need a complete pass.
        matched: set[str] = set()
        for decl, digest in zip(declarations, hashes):
            name = ModularCompiler._group_type_name(decl)
            if name not in arguments:
                continue
            identity = ModularTextWriter.sha256_text(ModuleUnitCompiler._fact_row([digest]))
            if name in matched or arguments[name] != identity:
                return False
            matched.add(name)
        return len(matched) == len(arguments)

    @staticmethod
    def _is_qualifiable(declaration: Any) -> bool:
        return isinstance(declaration, (ClassDecl, InterfaceDecl, RichEnumDecl)) and bool(declaration.name)

    def __init__(
        self,
        frontend: FrontendStage,
        type_identity: TypeIdentity,
        runtime_catalog: RuntimeHelperCatalog,
        analyze_fn: Callable[..., AnalyzedProgram],
        lowerer_fn: Callable[..., Any],
        finalize_unit_fn: Callable[[IRModule], None],
        result_fn: Callable[..., CompilerResult],
        failure_for_fn: Callable[[Exception], CompilerFailure],
        gpu_payloads_fn: Callable[[CompilerOptions], tuple[tuple[str, ...], tuple[str, ...], bool]],
        freestanding_runtime: Any = None,
    ) -> None:
        self.frontend = frontend
        self.type_identity = type_identity
        self.runtime_catalog = runtime_catalog
        self._analyze = analyze_fn
        self._lowerer = lowerer_fn
        self._finalize_unit = finalize_unit_fn
        self._result = result_fn
        self._failure_for = failure_for_fn
        self._gpu_payloads = gpu_payloads_fn
        self._freestanding_runtime = freestanding_runtime
        self.input_scan: ModularGroupScan | None = None

    @staticmethod
    def context_digest(
        options: CompilerOptions,
        target: str,
        native_defines: Sequence[tuple[str, str]],
        dsp_only_roots: Sequence[tuple[str, str]],
        stdlib_archive_digest: str = "",
        *,
        require_reachability: bool = False,
        syntax_only: bool = False,
    ) -> str:
        h = hashlib.sha256(b"btrc-modular-context-v3\n")
        base_ctx = ModuleUnitCompiler._cache_context(
            options, target, native_defines, stdlib_archive_digest, syntax_only=syntax_only
        )
        ModuleUnitCompiler._append_key_field(h, base_ctx)
        for flag in (
            options.warn_nullable,
            options.report_ui_escapes,
            options.warn_unmarked_blocking,
            options.error_unmarked_blocking,
        ):
            ModuleUnitCompiler._append_key_field(h, "1" if flag else "0")
        dsp_map = dict(dsp_only_roots)
        dsp_keys = sorted(dsp_map)
        ModuleUnitCompiler._append_key_field(h, str(len(dsp_keys)))
        for k in dsp_keys:
            ModuleUnitCompiler._append_key_field(h, k)
            ModuleUnitCompiler._append_key_field(h, dsp_map[k])
        if require_reachability:
            ModuleUnitCompiler._append_key_field(h, "stdlib-source-reachability")
        return h.hexdigest()

    @staticmethod
    def latest_pointer_key(context: str, root_source_path: str) -> str:
        return ProgramInterface.cache_key(ModularGenerationRecord.LATEST_KIND, root_source_path, context)

    @staticmethod
    def store_text_blob(store: ModuleUnitStore, tag: str, text: str, input_path: str | None) -> str:
        digest = ModularTextWriter.sha256_text(text)
        key = ProgramInterface.cache_key(ModularGenerationRecord.BLOB_KIND, tag, digest)
        prior = store.load_module_unit(key, input_path)
        if prior is None or prior[0] != ModularGenerationRecord.BLOB_KIND or prior[1] != text:
            store.store_module_unit(key, ModularGenerationRecord.BLOB_KIND, text, input_path)
        return key

    @staticmethod
    def load_text_blob(store: ModuleUnitStore, key: str, expected_digest: str, input_path: str | None) -> str | None:
        loaded = store.load_module_unit(key, input_path)
        if loaded is None or loaded[0] != ModularGenerationRecord.BLOB_KIND:
            return None
        if ModularTextWriter.sha256_text(loaded[1]) != expected_digest:
            return None
        return loaded[1]

    @classmethod
    def declarations_need_foreign_bodies(cls, declarations: Sequence[Any], include_realtime: bool = False) -> bool:
        return any(cls.declaration_needs_foreign_bodies(decl, include_realtime) for decl in declarations)

    @staticmethod
    def declaration_needs_foreign_bodies(decl: Any, include_realtime: bool = False) -> bool:
        # GPU lowering and DSP graph validation follow calls into helpers.
        # An effect summary cannot substitute for their implementations.
        if isinstance(decl, FunctionDecl):
            return (
                decl.is_nothrow
                or decl.is_noalloc
                or decl.is_alloc_arena
                or decl.gpu is not None
                or bool(decl.dsp_mode)
                or (include_realtime and decl.is_realtime)
            )
        if isinstance(decl, ClassDecl):
            if decl.dsp_mode:
                return True
            for member in decl.members:
                if isinstance(member, MethodDecl) and (
                    member.is_nothrow
                    or member.is_noalloc
                    or member.is_alloc_arena
                    or member.gpu is not None
                    or member.dsp_mode
                    or (include_realtime and member.is_realtime)
                ):
                    return True
        elif isinstance(decl, AnnotationDecl):
            return any(tag != "blocking" and not tag.startswith("blocking:") for tag in decl.forbids)
        return False

    @staticmethod
    def compute_group_interface(
        declarations: Sequence[Any], declaration_hashes: list[str] | None = None
    ) -> tuple[str, str, str]:
        iface_renderer = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body)
        body_renderer = AstCanonicalRenderer.position_free_renderer()
        header_parts = [ProgramInterface.HEADER]
        hdr_digests: list[str] = declaration_hashes if declaration_hashes is not None else []
        extra_bodies: list[str] = []
        for decl in declarations:
            rendered = iface_renderer.render(decl)
            header_parts.append(f"{len(rendered.encode('utf-8', errors='surrogatepass'))}:{rendered}")
            hdr_digests.append(ModularTextWriter.sha256_text(rendered))
            if isinstance(decl, FunctionDecl):
                if decl.body is not None and (
                    getattr(decl, "generic_value_params", None) or decl.gpu is not None or decl.dsp_mode
                ):
                    extra_bodies.append(ModularTextWriter.sha256_text(body_renderer.render(decl.body)))
            elif isinstance(decl, ClassDecl) and not decl.is_aspect and not decl.generic_params:
                if getattr(decl, "generic_value_params", None):
                    extra_bodies.append(ModularTextWriter.sha256_text(body_renderer.render(decl)))
                else:
                    for m in decl.members:
                        if (
                            isinstance(m, MethodDecl)
                            and m.body is not None
                            and (
                                m.name == "__del__"
                                or getattr(m, "generic_value_params", None)
                                or m.gpu is not None
                                or m.dsp_mode
                            )
                        ):
                            extra_bodies.append(ModularTextWriter.sha256_text(body_renderer.render(m.body)))
        header = "".join(header_parts)
        hdr_digest = ModularTextWriter.sha256_text("".join(hdr_digests))
        extra = "".join(extra_bodies)
        mod_hash = ModularTextWriter.sha256_text(f"{hdr_digest}\n{extra}") if extra else hdr_digest
        return header, hdr_digest, mod_hash

    @staticmethod
    def summaries_for_declarations(declarations: Sequence[Any], analyzed: AnalyzedProgram) -> list[CallableSummary]:
        entries: list[CallableSummary] = []
        seen: set[str] = set()
        unreached = analyzed.unreached_stdlib_bodies
        blocking = analyzed.inferred_blocking_effects
        realtime = analyzed.realtime_witnesses
        nonreturning = analyzed.nonreturning_callable_ids

        def add(label: str, callable_: FunctionDecl | MethodDecl | None = None) -> None:
            if label in seen:
                return
            if callable_ is not None and (callable_.body is None or id(callable_.body) in unreached):
                return
            seen.add(label)
            category, operation, path = realtime.get(label, ("", "", ()))
            entries.append(
                CallableSummary(
                    label,
                    blocking.get(label, ""),
                    category,
                    operation,
                    path,
                    callable_ is not None and id(callable_) in nonreturning,
                    tuple(sorted(OwnershipAnalyzer.owned_transfer_param_indices(callable_))) if callable_ else (),
                    analyzed.borrow_only_parameters.get(id(callable_), ()) if callable_ else (),
                )
            )

        for decl in declarations:
            if isinstance(decl, FunctionDecl):
                add(decl.name, decl)
            elif isinstance(decl, ClassDecl) and not decl.is_aspect:
                for m in decl.members:
                    if isinstance(m, MethodDecl):
                        add(f"{decl.name}.{m.name}", m)
                    elif isinstance(m, PropertyDecl):
                        if m.has_getter and id(m.getter_body) not in unreached:
                            add(f"{decl.name}.{m.name}.get")
                        if m.has_setter and id(m.setter_body) not in unreached:
                            add(f"{decl.name}.{m.name}.set")
        return entries

    @classmethod
    def prepare_group_interface(
        cls,
        declarations: Sequence[Any],
        line_numbers: GroupLineNumbers,
    ) -> ModularPreparedInterface:
        declaration_hashes: list[str] = []
        header, hdr_hash, mod_hash = cls.compute_group_interface(declarations, declaration_hashes)
        btri = InterfaceFile.write(
            declarations,
            ProgramInterface.callable_body,
            line_map=line_numbers.relative,
            modular_bodies=True,
        )
        return ModularPreparedInterface(
            header, hdr_hash, mod_hash, btri, ModularTextWriter.sha256_bytes(btri), declaration_hashes
        )

    @classmethod
    def prepare_whole_program_interfaces(
        cls,
        source: ResolvedSource,
        source_declarations: Sequence[Any],
        jobs: int = 1,
        profile: dict[str, float] | None = None,
        prebuilt: PrebuiltStdlib | None = None,
    ) -> dict[str, ModularPreparedInterface]:
        if source.stdlib_source:
            return {}
        scan = prebuilt.scan if prebuilt is not None else ModularGroupScan(source, jobs, profile)
        if len(scan.topo_order) >= ProgramInterface.MAX_SNAPSHOT_GROUPS:
            return {}
        # Restored semantic owners already have checked BTRI and BTRS files.
        # Syntax-only hits still need a fresh interface and analysis.
        groups = [grp for grp in scan.topo_order if prebuilt is None or grp not in prebuilt.records]
        decls_by_group: dict[str, list[Any]] = {grp: [] for grp in groups}
        for decl in source_declarations:
            pos = scan.source_map.map_line(getattr(decl, "line", 0))
            if pos is None or pos[0] not in scan.group_of_file:
                continue
            grp = scan.group_of_file[pos[0]]
            if grp in decls_by_group:
                decls_by_group[grp].append(decl)

        def render(group: str) -> tuple[str, ModularPreparedInterface]:
            return group, cls.prepare_group_interface(decls_by_group[group], scan.line_numbers)

        return dict(ProgramInterface.render_groups(groups, render, jobs, profile, "modular-interface"))

    @staticmethod
    def value_group(declarations: Sequence[Any]) -> bool:
        """An SDK data owner may also define ordinary helpers. Check layouts before publication."""
        data = False
        for decl in declarations:
            if isinstance(decl, StructDecl) or (
                isinstance(decl, ast.VarDeclStmt) and ModularCompiler._literal_constant(decl)
            ):
                data = True
            elif not isinstance(decl, FunctionDecl):
                return False
        return data

    @staticmethod
    def needs_imported_layouts(group: str, scan: ModularGroupScan, declarations: Sequence[Any]) -> bool:
        """An index needs its direct imports only for by-value record declarations."""
        return any(dep != group for dep in scan.outgoing[group]) and any(
            isinstance(decl, StructDecl) for decl in declarations
        )

    @staticmethod
    def imported_layouts(
        group: str,
        scan: ModularGroupScan,
        records: Mapping[str, ModularGroupRecord],
        declarations: Sequence[Any],
    ) -> set[str]:
        """Only checked direct imports can supply by-value field types."""
        layouts: set[str] = set()
        if not ModularCompiler.needs_imported_layouts(group, scan, declarations):
            return layouts
        for dep in scan.outgoing[group] - {group}:
            source = records.get(dep)
            if source and source.entry_shape:
                layouts.update(source.layout_names())
        return layouts

    @staticmethod
    def _plain_value_type(field_type: TypeExpr) -> bool:
        return not (
            field_type.pointer_depth
            or field_type.is_array
            or field_type.generic_args
            or field_type.is_nullable
            or field_type.nullable_outer_depth
            or field_type.generic_value is not None
            or field_type.array_pointer_depth
            or field_type.array_size is not None
            or field_type.elements
        )

    @staticmethod
    def _builtin_scalar(field_type: TypeExpr) -> bool:
        return (
            TypeSystem.is_numeric_type(field_type)
            and not TypeSystem.is_known_integer_typedef_name(field_type.base)
            and not field_type.base.startswith("enum ")
        )

    @staticmethod
    def _literal_constant(decl: ast.VarDeclStmt) -> bool:
        """A self-contained constant with an explicit scalar type and no initializer dependencies."""
        t = decl.type
        return (
            t is not None
            and t.is_const
            and not (t.is_volatile or t.is_extern or t.is_static or t.is_register or t.is_auto)
            and not (decl.is_state or decl.is_weak or decl.decorators)
            and ModularCompiler._plain_value_type(t)
            and ModularCompiler._builtin_scalar(t)
            and isinstance(decl.initializer, (ast.IntLiteral, ast.FloatLiteral, ast.BoolLiteral, ast.CharLiteral))
        )

    @staticmethod
    def _scalar_record(decl: StructDecl, layouts: set[str] | None = None) -> bool:
        """A value layout built entirely from scalars, checked direct imports and earlier local records."""
        if not decl.name or decl.is_forward or decl.is_union or decl.decorators or not decl.fields:
            return False
        field_names: set[str] = set()
        for member in decl.fields:
            if not isinstance(member, ast.FieldDef) or member.value is not None or member.is_position or member.is_flat:
                return False
            field_type = member.type
            if not member.name or member.name in field_names or not ModularCompiler._plain_value_type(field_type):
                return False
            field_names.add(member.name)
            if layouts and field_type.base.removeprefix("struct ") in layouts:
                continue
            if not ModularCompiler._builtin_scalar(field_type):
                return False
        return True

    @staticmethod
    def _indexed_instance_class(decl: ClassDecl) -> bool:
        """One indivisible class entry. No hidden storage, implicit calls or independent method slots."""
        if decl.must_close or decl.must_close_methods or decl.parent_generic_args or decl.dsp_mode:
            return False
        for member in decl.members:
            if isinstance(member, ast.FieldDecl):
                if (
                    member.access == "class"
                    or member.is_private_static
                    or member.is_weak
                    or member.is_state
                    or member.decorators
                    or member.initializer is not None
                    or not ModularCompiler._plain_value_type(member.type)
                    # The owner resolves any record field against checked
                    # imports before publishing this provisional index.
                    or not member.type.base
                ):
                    return False
            elif (
                not isinstance(member, MethodDecl)
                or member.is_abstract
                or member.is_override
                or (not member.is_constructor and StdlibReachability.always_reached(member))
            ):
                return False
        return True

    @staticmethod
    def _index_entries(
        rec: ModularGroupRecord,
        declarations: Sequence[Any],
        prepared: ModularPreparedInterface,
        summary: ModularPreparedSummary,
    ) -> None:
        """Prepare local hashes. Only the owner can approve the index against checked direct imports."""
        if (
            not declarations
            or len(declarations) != len(rec.symbol_names)
            or len(declarations) != len(prepared.declaration_hashes)
            or rec.has_pruned_bodies
        ):
            return
        shape = ModularTextWriter()
        owners: dict[str, int] = {}
        labels: dict[str, int] = {}
        methods: dict[str, MethodDecl] = {}
        for index, decl in enumerate(declarations):
            if not isinstance(decl, (FunctionDecl, ClassDecl, StructDecl, ast.VarDeclStmt)):
                return
            if not decl.name or decl.name in owners:
                return
            if decl.name != rec.symbol_names[index] or decl.name.startswith("__") or decl.name in ("main", "btrc_main"):
                return
            owners[decl.name] = index
            shape.write_str(decl.name)
            if isinstance(decl, ast.VarDeclStmt):
                if not ModularCompiler._literal_constant(decl):
                    return
                shape.write_str("constant")
                continue
            if isinstance(decl, StructDecl):
                # The record's own entry retains its complete ordered layout.
                shape.write_str("struct")
                continue
            instance = False
            if isinstance(decl, ClassDecl):
                if (
                    decl.parent
                    or decl.interfaces
                    or decl.generic_params
                    or decl.generic_value_params
                    or decl.is_aspect
                    or decl.is_abstract
                    or decl.is_ui
                    or decl.decorators
                    or not decl.members
                ):
                    return
                members = decl.members
                instance = any(
                    not isinstance(m, MethodDecl) or m.access != "class" or m.is_constructor for m in members
                )
                if instance and not ModularCompiler._indexed_instance_class(decl):
                    return
                shape.write_str("instance" if instance else "class")
            else:
                members = [decl]
                shape.write_str("function")
            # Keep the class digest for every ambiguous, inherited or implicit
            # reference. Only explicit receivers of a plain utility class split.
            split = (
                isinstance(decl, ClassDecl)
                and not instance
                and len(members) > 1
                and not (decl.must_close or decl.must_close_methods or decl.parent_generic_args or decl.dsp_mode)
                and all(
                    isinstance(m, MethodDecl)
                    and not (m.is_private_static or m.is_override or m.is_abstract)
                    and not StdlibReachability.always_reached(m)
                    for m in members
                )
            )
            if split:
                shape.write_str("methods")
            # Instance members have no independent lookup slots. The owning
            # entry includes their order, full layout, signatures and effects.
            if not instance:
                shape.write_int(len(members))
            for member in members:
                if isinstance(member, ast.FieldDecl):
                    continue
                if isinstance(decl, ClassDecl) and (
                    not isinstance(member, MethodDecl)
                    or member.generic_params
                    or member.generic_value_params
                    or member.name.startswith("__")
                ):
                    return
                if member.body is None or member.decorators or member.gpu is not None or member.dsp_mode:
                    return
                label = decl.name + "." + member.name if isinstance(decl, ClassDecl) else decl.name
                if label in labels:
                    return
                labels[label] = index
                if not instance:
                    shape.write_str(label)
                if split:
                    methods[label] = member
        # Attach all effects and ownership facts to the same declaration as its signature.
        if len(labels) != len(summary.rows):
            return
        rows: list[list[CallableSummary]] = [[] for _ in declarations]
        for row in summary.rows:
            if row.label not in labels:
                return
            rows[labels[row.label]].append(row)
        rec.entry_shape = ModularTextWriter.sha256_text(shape.finish())
        for digest, own in zip(prepared.declaration_hashes, rows):
            effect = summary.digest if len(rows) == 1 else ModularTextWriter.sha256_bytes(SummaryFile.write(own))
            rec.entry_hashes.append(ModularTextWriter.sha256_text(digest + effect))
        if methods:
            renderer = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body)
            for row in summary.rows:
                if row.label in methods:
                    signature = ModularTextWriter.sha256_text(renderer.render(methods[row.label]))
                    effect = ModularTextWriter.sha256_bytes(SummaryFile.write([row]))
                    rec.method_names.append(row.label)
                    rec.method_hashes.append(ModularTextWriter.sha256_text(signature + effect))

    @staticmethod
    def _bind_layouts(
        rec: ModularGroupRecord,
        declarations: Sequence[Any],
        layouts: dict[str, str],
        storage: set[str],
        local_names: set[str],
        reads: ModularGroupReads | None = None,
    ) -> bool:
        """Prove every storage dependency, then bind the signatures that expose it."""
        if not rec.entry_shape:
            return True

        def bind(digest: str, names: list[str]) -> str:
            values = [layouts[name] for name in names if name in layouts]
            if not values:
                return digest
            return ModularTextWriter.sha256_text(digest + "".join(values))

        # Only an unambiguous direct import can supply storage. An inferred
        # result may refer to a private dependency, but cannot declare it here.
        available = {name for name in storage if layouts.get(name)}
        if len(rec.type_names) > len(rec.qualifiable_names):
            for index, decl in enumerate(declarations):
                if isinstance(decl, StructDecl):
                    if decl.name in layouts or not ModularCompiler._scalar_record(decl, available):
                        return False
                    fields = {member.type.base.removeprefix("struct ") for member in decl.fields}
                    layouts[decl.name] = rec.entry_hashes[index] = bind(rec.entry_hashes[index], sorted(fields))
                    available.add(decl.name)
        # Records can embed only earlier records. Classes and signatures can
        # use any checked local record, so bind them after the record pass.
        if rec.qualifiable_names:
            for index, decl in enumerate(declarations):
                if not isinstance(decl, ClassDecl):
                    continue
                embedded = {
                    member.type.base.removeprefix("struct ")
                    for member in decl.members
                    if isinstance(member, ast.FieldDecl) and not ModularCompiler._builtin_scalar(member.type)
                }
                if not embedded.issubset(available):
                    return False
                if embedded:
                    rec.entry_hashes[index] = bind(rec.entry_hashes[index], sorted(embedded))
        if not layouts and not local_names:
            return True
        signatures = (
            reads.signatures
            if reads is not None
            else ModularGroupReads.signature_reads(rec, declarations, layouts.keys())
        )
        for slot, names in signatures.items():
            local_names.difference_update(names)
            if not layouts:
                continue
            if slot < len(rec.entry_hashes):
                rec.entry_hashes[slot] = bind(rec.entry_hashes[slot], names)
            else:
                pos = slot - len(rec.entry_hashes)
                rec.method_hashes[pos] = bind(rec.method_hashes[pos], names)
        return True

    @staticmethod
    def _record_uses(
        rec: ModularGroupRecord,
        declarations: Sequence[Any],
        header: str,
        scan: ModularGroupScan,
        records: Mapping[str, ModularGroupRecord],
        reads: ModularGroupReads | None = None,
        entries: ModularEntryIndex | None = None,
    ) -> None:
        """Keep named reads and references which callers can inherit through defaults, types or templates."""
        reached = scan.reached[rec.group]
        direct = scan.outgoing[rec.group] if rec.entry_shape and rec.type_names else frozenset()
        if entries is not None and reads is not None and not rec.preproc_texts:
            candidates, methods, layouts, storage = entries.project(rec, reads, reached, direct)
        else:
            # Directives read every visible declaration. Also use the full
            # inventory when an indexed supplier is unavailable.
            candidates, methods, layouts, storage = set(), set(), {}, set()
            for dep in reached:
                if dep != rec.group and (source := records.get(dep)) is not None and source.entry_shape:
                    candidates.update(source.symbol_names)
                    methods.update(source.method_names)
                    if len(source.type_names) > len(source.qualifiable_names):
                        layout_names = source.layout_names()
                        for name, digest in zip(source.symbol_names, source.entry_hashes):
                            if name in layout_names:
                                if dep in direct:
                                    storage.add(name)
                                layouts[name] = "" if name in layouts else digest
        # Never suppress ambiguous names. Only checked classes and literal
        # constants absent from every signature can stay owner-local.
        local_names = ModularGroupReads.local_names(rec, declarations)
        local_names.difference_update(candidates)
        if not ModularCompiler._bind_layouts(rec, declarations, layouts, storage, local_names, reads):
            local_names.clear()
            rec.entry_shape = ""
            rec.entry_hashes.clear()
            rec.method_names.clear()
            rec.method_hashes.clear()
        # Redeclaring a visible name reads its overload family even without a call.
        names = candidates.intersection(rec.symbol_names)
        if rec.entry_shape and len(rec.symbol_names) > 1:
            candidates.update(rec.symbol_names)
        methods.update(rec.method_names)
        candidates.update(methods)
        if not candidates:
            return
        if reads is None:
            StdlibReachability.mentioned_names(list(declarations), names, methods)
        else:
            names.update(reads.names)
            for label in reads.receivers:
                names.add(label if label in methods else label.rpartition(".")[0])
        # Methods within the owner can refer to one another without a receiver.
        for label in rec.method_names:
            if label.rpartition(".")[2] in names:
                names.add(label)
        used = sorted(candidates if rec.preproc_texts else candidates & names)
        rec.used_entries = used
        # Aliases, inferred types and templates in unindexed groups can
        # expose any layout the owner reads.
        rec.exposed_entries = []
        for name in used:
            if name in local_names:
                exposed = False
            elif name in layouts:
                exposed = not rec.entry_shape or not layouts[name]
            else:
                exposed = f'"{name.rpartition(".")[2]}"' in header
            if rec.preproc_texts or rec.header_hash != rec.interface_content_hash or exposed:
                rec.exposed_entries.append(name)

    @classmethod
    def build_group_record(
        cls,
        group: str,
        scan: ModularGroupScan,
        declarations: Sequence[Any],
        analyzed: AnalyzedProgram,
        source: ResolvedSource,
        prepared: ModularPreparedInterface | None = None,
        summary: ModularPreparedSummary | None = None,
    ) -> tuple[ModularGroupRecord, str, bytes, bytes]:
        rec = ModularGroupRecord(
            group=group, source_digest=scan.source_digests[group], native_digest=scan.native_digests.get(group, "")
        )
        if prepared is None:
            prepared = cls.prepare_group_interface(declarations, scan.line_numbers)
        header = prepared.header
        rec.header_hash = prepared.header_hash
        rec.interface_content_hash = prepared.interface_content_hash
        btri = prepared.btri
        rec.btri_digest = prepared.btri_digest
        if summary is None:
            summary = ModularPreparedSummary.prepare(declarations, analyzed)
        btrs = summary.btrs
        rec.btrs_digest = summary.digest
        rec.needs_foreign_bodies = cls.declarations_need_foreign_bodies(declarations)
        rec.has_realtime_safe = False
        unreached = analyzed.unreached_stdlib_bodies
        group_file_ids: set[str] = set()
        exp_seen: set[str] = set()

        for decl in declarations:
            pos = scan.source_map.map_line(getattr(decl, "line", 0))
            file_path = pos[0] if pos is not None else ""
            fid = source.graph.identity(file_path) if file_path else ""
            if fid:
                group_file_ids.add(fid)
            if isinstance(decl, (FunctionDecl, ast.VarDeclStmt)):
                exp_sym = ExportAnalyzer.symbol(decl)
                if exp_sym:
                    exp_seen.add(exp_sym)
            if isinstance(decl, FunctionDecl):
                if decl.is_realtime or decl.dsp_mode == "elementwise":
                    rec.has_realtime_safe = True
                if decl.name in ("main", "btrc_main"):
                    rec.has_main_entry = True
                if decl.body is not None and id(decl.body) in unreached:
                    rec.has_pruned_bodies = True
            elif isinstance(decl, ClassDecl):
                for m in decl.members:
                    if isinstance(m, MethodDecl):
                        if m.is_realtime or m.dsp_mode == "elementwise":
                            rec.has_realtime_safe = True
                        if m.body is not None and id(m.body) in unreached:
                            rec.has_pruned_bodies = True
                    elif isinstance(m, PropertyDecl):
                        if (m.getter_body is not None and id(m.getter_body) in unreached) or (
                            m.setter_body is not None and id(m.setter_body) in unreached
                        ):
                            rec.has_pruned_bodies = True
            if isinstance(decl, PreprocessorDirective) and fid:
                rec.preproc_files.append(fid)
                rec.preproc_texts.append(decl.text)
            if fid:
                for sym in ModularCompiler._declaration_symbol_names(decl):
                    rec.symbol_names.append(sym)
                    rec.symbol_files.append(fid)
                tname = ModularCompiler._group_type_name(decl)
                if tname:
                    rec.type_names.append(tname)
                    rec.type_files.append(fid)
                if ModularCompiler._is_qualifiable(decl):
                    rec.qualifiable_names.append(decl.name)
                    rec.qualifiable_files.append(fid)

        # Keep the sites owned by this group. An unrelated consumer may be
        # the last remaining source of a weak target in the program.
        local_weak_targets: set[str] = set()
        for line, base in analyzed.weak_target_sites:
            pos = scan.source_map.map_line(line)
            if pos is not None and source.graph.identity(pos[0]) in group_file_ids:
                local_weak_targets.add(base)
        rec.weak_targets = sorted(local_weak_targets)
        rec.exports = sorted(exp_seen)
        for diag in analyzed.diags:
            if diag.severity != "warning":
                continue
            pos = scan.source_map.map_line(diag.line)
            if pos is None:
                continue
            fid = source.graph.identity(pos[0])
            if fid not in group_file_ids:
                continue
            u_idx = diag.line - scan.stdlib_line_count - 1
            text_line = scan.user_lines[u_idx] if 0 <= u_idx < len(scan.user_lines) else ""
            rec.warnings.append(ModularCachedWarning(diag.message, pos[0], pos[1], diag.col, text_line, True))
        sdk_count = sum(isinstance(getattr(d, "source_file", None), CompilerStdlibSource) for d in declarations)
        if not sdk_count or (sdk_count == len(declarations) and not rec.native_digest and cls.value_group(declarations)):
            cls._index_entries(rec, declarations, prepared, summary)
        return rec, header, btri, btrs

    @staticmethod
    def group_analysis_key(
        mod_context: str,
        group: str,
        scan: ModularGroupScan,
        records: Mapping[str, ModularGroupRecord],
        needs_foreign_bodies: bool,
        stdlib_digest: str,
        consumer: ModularGroupRecord | None = None,
        entries: ModularEntryIndex | None = None,
    ) -> str:
        h = hashlib.sha256(b"btrc-group-analysis-input-v3\n")
        ModuleUnitCompiler._append_key_field(h, mod_context)
        ModuleUnitCompiler._append_key_field(h, group)
        ModuleUnitCompiler._append_key_field(h, scan.source_digests[group])
        ModuleUnitCompiler._append_key_field(h, scan.native_digests.get(group, ""))
        ModuleUnitCompiler._append_key_field(h, scan.import_edge_digests.get(group, ""))
        ModuleUnitCompiler._append_key_field(h, stdlib_digest)
        ModuleUnitCompiler._append_key_field(h, "1" if needs_foreign_bodies else "0")
        reached = scan.reached[group]
        deps = sorted(reached)
        consumer = consumer or records.get(group)
        used: set[str] = set()
        selected: dict[str, list[int]] = {}
        if consumer is not None and not needs_foreign_bodies:
            used.update(consumer.used_entries)
            for dep in deps:
                if dep != group and dep in records:
                    used.update(records[dep].exposed_entries)
            if entries is not None:
                selected = entries.read_slots(used, reached)
        ModuleUnitCompiler._append_key_field(h, str(len(deps)))
        for dep in deps:
            if dep == group:
                continue
            dep_rec = records.get(dep)
            if dep_rec is None:
                return ""
            projected = bool(dep_rec.entry_shape and consumer is not None and not needs_foreign_bodies)
            if entries is not None and (not dep_rec.entry_shape or projected) and entries.append_row(h, dep_rec, selected):
                if needs_foreign_bodies:
                    ModuleUnitCompiler._append_key_field(h, dep_rec.source_digest)
                continue
            ModuleUnitCompiler._append_key_field(h, dep)
            if projected:
                ModuleUnitCompiler._append_key_field(h, dep_rec.entry_shape)
                for name, digest in zip(dep_rec.symbol_names, dep_rec.entry_hashes):
                    ModuleUnitCompiler._append_key_field(h, digest if name in used else "")
                for name, digest in zip(dep_rec.method_names, dep_rec.method_hashes):
                    ModuleUnitCompiler._append_key_field(h, digest if name in used else "")
            else:
                ModuleUnitCompiler._append_key_field(h, dep_rec.interface_content_hash)
                ModuleUnitCompiler._append_key_field(h, dep_rec.btrs_digest)
            ModuleUnitCompiler._append_key_field(h, dep_rec.native_digest)
            if needs_foreign_bodies:
                ModuleUnitCompiler._append_key_field(h, dep_rec.source_digest)
        return ProgramInterface.cache_key(ModularGroupRecord.RECORD_KIND, group, h.hexdigest())

    @staticmethod
    def _fact_row(values: Sequence[str]) -> str:
        return "".join(f"{len(v.encode('utf-8', errors='surrogatepass'))}:{v}" for v in values)

    @classmethod
    def canonical_generic_demands(cls, analyzed: AnalyzedProgram) -> list[str]:
        renderer = AstCanonicalRenderer.position_free_renderer()
        seen: set[str] = set()
        for base, instances in analyzed.generic_instances.items():
            for args in instances:
                seen.add(cls._fact_row(["C", base, *(renderer.render(arg) for arg in args)]))
        for (class_base, method_name), instances in analyzed.generic_method_instances.items():
            for class_args, method_args in instances:
                seen.add(
                    cls._fact_row(
                        [
                            "M",
                            class_base,
                            method_name,
                            str(len(class_args)),
                            *(renderer.render(a) for a in class_args),
                            *(renderer.render(a) for a in method_args),
                        ]
                    )
                )
        for owner in analyzed.callable_owner_demands:
            owner_info = analyzed.class_table.get(owner)
            if owner_info is not None and owner_info.generic_params:
                seen.add(f"O:{owner}")
        return sorted(seen)

    @staticmethod
    def unreached_stdlib_names(source_declarations: Sequence[Any], analyzed: AnalyzedProgram) -> list[str]:
        names: set[str] = set()
        unreached_decls = analyzed.unreached_stdlib_declarations
        unreached_bodies = analyzed.unreached_stdlib_bodies
        for decl in source_declarations:
            if id(decl) in unreached_decls:
                if isinstance(decl, TypedefDecl) and decl.alias:
                    names.add(decl.alias)
                elif getattr(decl, "name", ""):
                    names.add(decl.name)
                if isinstance(decl, EnumDecl):
                    for item in decl.values:
                        if item.name:
                            names.add(item.name)
                elif isinstance(decl, RichEnumDecl):
                    for var in decl.variants:
                        if var.name:
                            names.add(var.name)
                elif isinstance(decl, ClassDecl):
                    for iface in decl.interfaces:
                        if iface:
                            names.add(iface)
            elif isinstance(decl, ClassDecl):
                for m in decl.members:
                    if isinstance(m, MethodDecl) and m.body is not None and id(m.body) in unreached_bodies:
                        names.add(m.name)
        return sorted(names)

    @staticmethod
    def collect_lexical_type_names(analyzed: AnalyzedProgram) -> list[str]:
        names: set[str] = set()
        names.update(analyzed.class_table)
        names.update(analyzed.interface_table)
        names.update(analyzed.enum_table)
        names.update(analyzed.rich_enum_table)
        names.update(analyzed.struct_table)
        names.update(
            decl.alias for decl in analyzed.program.declarations if isinstance(decl, TypedefDecl) and decl.alias
        )
        for table in (analyzed.class_table, analyzed.interface_table):
            for info in table.values():
                names.update(info.generic_params)
        for info in analyzed.class_table.values():
            for method in info.methods.values():
                names.update(getattr(method, "generic_params", ()))
        for fn in analyzed.function_table.values():
            names.update(getattr(fn, "generic_params", ()))
        return sorted(names)

    def _cycle_metadata(self, analyzed: AnalyzedProgram) -> CycleMetadata:
        from ..ir.lowering.session import LoweringSession

        dummy_mod = IRModule()
        session = LoweringSession(
            module=dummy_mod,
            node_types=analyzed.node_types,
            runtime_helpers=self.runtime_catalog.selection(),
        )
        types = CTypeLowerer(session, analyzed, type_identity=self.type_identity)
        values = ManagedValueSemantics(analyzed, self.type_identity, types)
        return CycleMetadata(analyzed, values, self.type_identity)

    def collect_cycle_facts(self, analyzed: AnalyzedProgram) -> tuple[list[str], list[str]]:
        cycles = self._cycle_metadata(analyzed)
        cyc_rt: set[str] = set()
        vis: set[str] = set()
        for cname, info in analyzed.class_table.items():
            if info.generic_params:
                continue
            if cycles.emitted_may_cycle(cname):
                cyc_rt.add(cname)
            if cycles.emitted_has_visitor(cname):
                vis.add(cname)
        for iname in analyzed.interface_table:
            if cycles.emitted_may_cycle(iname):
                cyc_rt.add(iname)
        for base, instances in analyzed.generic_instances.items():
            info = analyzed.class_table.get(base)
            if info is None or not info.generic_params:
                continue
            for args in instances:
                mangled = self.type_identity.specialization_symbol(base, args)
                if cycles.emitted_may_cycle(mangled):
                    cyc_rt.add(mangled)
                if cycles.generic_instance_needs_visitor(base, list(args)):
                    vis.add(mangled)
        return sorted(cyc_rt), sorted(vis)

    @staticmethod
    def _seed_cycles(
        cycles: CycleMetadata,
        analyzed: AnalyzedProgram,
        type_identity: TypeIdentity,
        cyclable_rt: frozenset[str],
        inherited_visitors: frozenset[str],
    ) -> None:
        cycles.seed_runtime_visitors(inherited_visitors)
        for cname, info in analyzed.class_table.items():
            if info.generic_params:
                continue
            cyc = cname in cyclable_rt
            cycles._emitted_may_cycle[cname] = cyc
            cycles._may_cycle_cache[cname] = cyc
        for iname in analyzed.interface_table:
            cycles._emitted_may_cycle[iname] = iname in cyclable_rt
        for base, instances in analyzed.generic_instances.items():
            info = analyzed.class_table.get(base)
            if info is None or not info.generic_params:
                continue
            for args in instances:
                mangled = type_identity.specialization_symbol(base, args)
                cyc = mangled in cyclable_rt
                cycles._emitted_may_cycle[mangled] = cyc
                cycles._may_cycle_cache[mangled] = cyc
        orig_type_may_cycle = cycles.type_may_cycle

        def seeded_type_may_cycle(type_expr: TypeExpr) -> bool:
            canon = cycles._values.canonical(type_expr) or type_expr
            if cycles._values.is_mutex(canon):
                return orig_type_may_cycle(canon)
            if not cycles._values.is_arc(canon):
                return False
            emitted = cycles._emitted_name(canon)
            if emitted in cycles._emitted_may_cycle:
                return cycles._emitted_may_cycle[emitted]
            return orig_type_may_cycle(canon)

        cycles.type_may_cycle = seeded_type_may_cycle  # type: ignore[method-assign]

    def _load_latest_generation(
        self,
        store: ModuleUnitStore,
        context: str,
        root_source_path: str,
        input_path: str | None,
        *,
        incremental: bool = False,
    ) -> ModularGenerationRecord | None:
        ptr_key = self.latest_pointer_key(context, root_source_path)
        gen_digest = ProgramInterface.cached_input(store, ptr_key, ModularGenerationRecord.LATEST_KIND, input_path)
        if not gen_digest:
            return None
        gen_key = ProgramInterface.cache_key(ModularGenerationRecord.RECORD_KIND, root_source_path, gen_digest)
        loaded = store.load_module_unit(gen_key, input_path)
        if loaded is None or loaded[0] != ModularGenerationRecord.RECORD_KIND:
            return None
        if ModularTextWriter.sha256_text(loaded[1]) != gen_digest:
            return None
        gen = ModularGenerationRecord.from_text(loaded[1], incremental=incremental)
        if gen is None or gen.context != context:
            return None
        return gen

    def publish_whole_program(
        self,
        store: ModuleUnitStore,
        context: str,
        source: ResolvedSource,
        source_declarations: Sequence[Any],
        analyzed: AnalyzedProgram,
        build: ModuleUnitBuild,
        options: CompilerOptions,
        input_path: str | None,
        native_plan: NativeLinkPlan,
        prepared_interfaces: Mapping[str, ModularPreparedInterface] | None = None,
        prebuilt: PrebuiltStdlib | None = None,
        profile: dict[str, float] | None = None,
    ) -> None:
        snap = build.generation_snapshot
        if snap is None or source.stdlib_source or options.stdlib_archive is not None:
            return
        if native_plan.generated_units and options.package_archives:
            return
        scan = prebuilt.scan if prebuilt is not None else ModularGroupScan(source, options.module_jobs, profile)
        if len(scan.topo_order) >= ProgramInterface.MAX_SNAPSHOT_GROUPS:
            return
        decls_by_group: dict[str, list[Any]] = {grp: [] for grp in scan.topo_order}
        # This superset only filters the worker payload. Checked records in
        # the consumer's closure are the sole source of layout digests.
        possible_layouts: set[str] = set()
        for decl in source_declarations:
            pos = scan.source_map.map_line(getattr(decl, "line", 0))
            if pos is None or pos[0] not in scan.group_of_file:
                continue
            grp = scan.group_of_file[pos[0]]
            if grp in decls_by_group:
                decls_by_group[grp].append(decl)
                if isinstance(decl, StructDecl):
                    possible_layouts.add(decl.name)

        if prebuilt is not None:
            for record in prebuilt.records.values():
                if len(record.type_names) > len(record.qualifiable_names):
                    possible_layouts.update(record.layout_names())

        invocation_users = scan.invocation_users(source)

        prev_gen = self._load_latest_generation(store, context, source.root_source_path, input_path)
        inputs = ModularAnalysisInputs(scan, prev_gen)
        prior_rows = inputs.rows

        # The syntax pool has closed. Every missing group can now prepare its
        # effect summary and local entry hashes from the analyzed snapshot.
        interfaces = prepared_interfaces or {}
        independent = [
            grp for grp in scan.topo_order if grp in interfaces and (prebuilt is None or grp not in prebuilt.records)
        ]

        def build_record(grp: str) -> tuple[ModularGroupRecord, str, bytes, bytes]:
            return self.build_group_record(
                grp,
                scan,
                decls_by_group[grp],
                analyzed,
                source,
                prepared=interfaces.get(grp),
                summary=prebuilt.verified_summaries.get(grp) if prebuilt is not None else None,
            )

        def render(grp: str) -> tuple[ModularGroupRecord, bytes, ModularGroupReads]:
            rec, _, _, btrs = build_record(grp)
            prior = prior_rows.get(grp)
            reads = ModularGroupReads.collect(rec, decls_by_group[grp], scan, possible_layouts)
            return rec, b"" if prior and prior.btrs_digest == rec.btrs_digest else btrs, reads

        built_records: dict[str, ModularGroupRecord] = {}
        entries = ModularEntryIndex()
        pending = ProgramInterface.render_groups(independent, render, options.module_jobs, profile, "modular-record")
        local_groups = set(independent)
        with closing(pending):
            for grp in scan.topo_order:
                if prebuilt is not None and grp in prebuilt.records:
                    built_records[grp] = prebuilt.records[grp]
                    entries.add(built_records[grp])
                    continue
                own = decls_by_group[grp]
                if grp in local_groups:
                    rec, btrs, reads = next(pending)
                    if rec.group != grp or rec.btri_digest != interfaces[grp].btri_digest:
                        raise CodegenError("internal compiler error: malformed modular group record")
                    header, btri = interfaces[grp].header, interfaces[grp].btri
                else:
                    rec, header, btri, btrs = build_record(grp)
                    reads = ModularGroupReads.collect(rec, own, scan, possible_layouts)
                if not rec.needs_foreign_bodies and rec.has_realtime_safe:
                    if "" in invocation_users or grp in invocation_users:
                        rec.needs_foreign_bodies = True
                self._record_uses(rec, own, header, scan, built_records, reads, entries)
                built_records[grp] = rec
                entries.add(rec)
                # Publish keys only after all dependencies and worker exits are checked.
                prior = prior_rows.get(grp)
                if prior is None or prior.btri_digest != rec.btri_digest:
                    ProgramInterface.store_binary(store, ModularGroupRecord.BTRI_KIND, "group:" + grp, btri, input_path)
                if prior is None or prior.btrs_digest != rec.btrs_digest:
                    ProgramInterface.store_binary(store, ModularGroupRecord.BTRS_KIND, "group:" + grp, btrs, input_path)
            # Exhaustion checks worker exits. Early close terminates the pool on a binding error.
            if next(pending, None) is not None:
                raise CodegenError("internal compiler error: unexpected modular group record")

        # Only the stability proof needs dependency order. Once records
        # are bound, each missing key reads an immutable snapshot. Leaves
        # have no dependency inventory worth sending to a worker.
        key_entries: ModularEntryIndex | None = None

        def compute_key(grp: str) -> tuple[str, str]:
            rec = built_records[grp]
            return grp, self.group_analysis_key(
                context,
                grp,
                scan,
                built_records,
                rec.needs_foreign_bodies,
                scan.stdlib_source_digest,
                entries=key_entries,
            )

        analysis_keys: dict[str, str] = {}
        pending_keys: list[str] = []
        for grp in scan.topo_order:
            rec = built_records[grp]
            akey = inputs.previous_key(grp, rec)
            if not akey and prebuilt is not None:
                akey = prebuilt.verified_key(grp, context)
            if akey:
                analysis_keys[grp] = akey
            elif scan.outgoing[grp]:
                pending_keys.append(grp)
            else:
                analysis_keys[grp] = compute_key(grp)[1]
            inputs.retire(grp, rec)

        if len(pending_keys) > 1:
            entries.prepare_keys()
        key_entries = entries
        analysis_keys.update(
            ProgramInterface.render_groups(pending_keys, compute_key, options.module_jobs, profile, "modular-key")
        )
        del entries, key_entries
        for grp in scan.topo_order:
            rec = built_records[grp]
            prow = prior_rows.get(grp)
            akey = analysis_keys[grp]
            if not akey:
                continue
            if prow is None or prow.analysis_key != akey:
                store.store_module_unit(akey, ModularGroupRecord.RECORD_KIND, rec.to_text(), input_path)
            if prebuilt is not None and not source.qualified_names:
                prebuilt.publish(store, rec, built_records, input_path, snap.group_shards.get(grp, 0), context, akey)

        gen = ModularGenerationRecord()
        gen.context = context
        gen.stdlib_source_digest = scan.stdlib_source_digest
        gen.native_identity = (source.native_cache_identity or "") if source.native_plan.bindings else ""
        gen.qualified_names = source.qualified_names
        gen.primary_key = self.store_text_blob(store, "primary", build.primary, input_path)
        gen.primary_digest = ModularTextWriter.sha256_text(build.primary)
        if snap.runtime_unit_text:
            gen.runtime_key = self.store_text_blob(store, "runtime", snap.runtime_unit_text, input_path)
            gen.runtime_digest = ModularTextWriter.sha256_text(snap.runtime_unit_text)
        gen.program_releases_cyclable = snap.program_releases_cyclable
        gen.releases_cyclable_count = snap.releases_cyclable_count
        gen.group_order = list(scan.groups.names())
        for grp in gen.group_order:
            rec = built_records[grp]
            shards = snap.group_shards.get(grp, 1)
            gen.group_rows.append(
                ModularGenGroupRow(
                    grp,
                    rec.source_digest,
                    rec.native_digest,
                    analysis_keys.get(grp, ""),
                    rec.btri_digest,
                    rec.btrs_digest,
                    rec.interface_content_hash,
                    rec.header_hash,
                    shards,
                    prebuilt is not None and not source.qualified_names and prebuilt.has_package_syntax(grp),
                    scan.source_receipts[grp],
                )
            )
            gen.group_records.append(rec)
        unit_rows: list[ModularGenUnitRow] = []
        for urow in snap.unit_rows:
            if urow.kept and not urow.unit_key and urow.state_name in snap.unstored_unit_texts:
                urow = replace(
                    urow,
                    unit_key=self.store_text_blob(
                        store, "unit:" + urow.unit_name, snap.unstored_unit_texts[urow.state_name], input_path
                    ),
                )
            unit_rows.append(urow)
        gen.unit_rows = unit_rows
        gen.program_preprocessor = list(snap.shared_preprocessor)
        gen.program_unit_preprocessor = list(snap.unit_preprocessor)
        gen.program_error_atoms = list(snap.global_error_atoms)
        gen.program_owned_entries = {k: list(v) for k, v in snap.owned_entries.items()}
        gen.program_weak_targets = sorted(analyzed.weak_target_bases)
        gen.program_generic_instances = self.canonical_generic_demands(analyzed)
        gen.type_argument_groups = snap.type_argument_groups
        gen.program_kept_instances = list(snap.kept_instances)
        gen.program_helper_counts = dict(snap.helper_counts)
        gen.program_unreached_stdlib = self.unreached_stdlib_names(source_declarations, analyzed)
        cyc_rt, vis_types = self.collect_cycle_facts(analyzed)
        gen.program_cyclable_runtime_types = cyc_rt
        gen.program_visitor_types = vis_types
        gen.program_retained_helpers = list(native_plan.retained_runtime_helpers)
        for gunit in native_plan.generated_units:
            gkey = self.store_text_blob(store, "gen:" + gunit.name, gunit.source, input_path)
            gen.program_generated_units.append(
                ModularGenNativeUnitRow(
                    gunit.name,
                    gunit.language,
                    gunit.standard,
                    gunit.memory_management,
                    gkey,
                    ModularTextWriter.sha256_text(gunit.source),
                )
            )
        gen.program_exports = list(native_plan.exports)
        gen.program_module_roots = list(snap.program_module_roots)
        gen.program_native_headers = {k: list(v) for k, v in snap.program_native_headers.items()}
        gen.program_lexical_type_names = self.collect_lexical_type_names(analyzed)
        gen.file_order_digest = scan.file_order_digest
        gen.program_declaration_table = snap.program_declaration_table
        if snap.runtime_header_text:
            gen.runtime_header_digest, gen.runtime_header_key = ModularHeaderIndex.store_header_blob(
                store, ModularHeaderIndex.RUNTIME_HEADER, snap.runtime_header_text, input_path
            )
        if snap.program_header_text:
            gen.program_header_digest, gen.program_header_key = ModularHeaderIndex.store_header_blob(
                store, ModularHeaderIndex.PROGRAM_HEADER, snap.program_header_text, input_path
            )
        gen.program_header_symbols = list(snap.program_header_symbols)
        gen.program_header_structs = list(snap.program_header_structs)
        gen.package_headers = {k: list(v) for k, v in snap.package_headers.items()}
        gen.group_packages = dict(snap.group_packages)
        if prebuilt is not None and not source.qualified_names:
            gen.package_owners = prebuilt.package_owners
        gen.shard_flags = snap.shard_flags
        gen.cycle_rows = snap.cycle_rows
        gen.native_rows = snap.native_rows
        gen.reach_rows = snap.reach_rows
        gen.interface_digests = snap.interface_digests
        gen.native_digests = snap.native_digests
        gen.unowned_natives_digest = snap.unowned_natives_digest
        gen.others_digest = snap.others_digest

        gen_text = gen.to_text()
        gen_digest = ModularTextWriter.sha256_text(gen_text)
        gen_key = ProgramInterface.cache_key(ModularGenerationRecord.RECORD_KIND, source.root_source_path, gen_digest)
        store.store_module_unit(gen_key, ModularGenerationRecord.RECORD_KIND, gen_text, input_path)
        ptr_key = self.latest_pointer_key(context, source.root_source_path)
        store.store_module_unit(
            ptr_key,
            ModularGenerationRecord.LATEST_KIND,
            ProgramInterface.input_receipt(ptr_key, gen_digest),
            input_path,
        )

    @staticmethod
    def _parse_single_group(group: str, source: ResolvedSource, scan: ModularGroupScan, filename: str) -> Program:
        spans = scan.line_spans_by_group.get(group)
        if not spans:
            return Program(declarations=[])
        lines: list[str] = []
        combined_lines: list[int] = []
        for start, end in spans:
            for i in range(start, end):
                lines.append(scan.user_lines[i])
                combined_lines.append(scan.stdlib_line_count + i + 1)
        if not combined_lines:
            return Program(declarations=[])
        lexer = Lexer("\n".join(lines), filename)
        try:
            tokens = lexer.tokenize()
        except LexerError as err:
            mapped = combined_lines[err.line - 1] if 1 <= err.line <= len(combined_lines) else combined_lines[-1]
            raise LexerError(err.message, mapped, err.col) from err
        for tok in tokens:
            if 1 <= tok.line <= len(combined_lines):
                tok.line = combined_lines[tok.line - 1]
            elif tok.line > len(combined_lines):
                tok.line = combined_lines[-1]
        for doc in lexer.doc_comments:
            if 1 <= doc.line <= len(combined_lines):
                doc.line = combined_lines[doc.line - 1]
            elif doc.line > len(combined_lines):
                doc.line = combined_lines[-1]
        return Parser(tokens, lexer.doc_comments).parse()

    @classmethod
    def _parse_ready_groups(
        cls,
        missing: list[str],
        owned: dict[str, list[Any]],
        source: ResolvedSource,
        scan: ModularGroupScan,
        filename: str,
        jobs: int,
        profile: dict[str, float] | None,
    ) -> bool:
        """Parse only syntax misses. Keep markers and diagnostics out of the worker transport."""
        if len(missing) < 2 or jobs <= 1:
            return True
        # The shared dispatch window keeps at most two replies per worker.
        limit = ProgramInterface.MAX_SNAPSHOT_BYTES // min(len(missing), 2 * jobs)

        def parse(group: str) -> tuple[str, bytes | None]:
            try:
                program = cls._parse_single_group(group, source, scan, filename)
            except (LexerError, ParseError, RecursionError):
                # The complete input decides whether this is the first error.
                return group, None
            try:
                data = InterfaceFile.write(program.declarations, None)
            except (TypeError, ValueError, OverflowError, RecursionError):
                return group, b""
            return group, data if len(data) <= limit else b""

        wave = ProgramInterface.render_groups(missing, parse, jobs, profile, "m2-parse")
        with closing(wave):
            for member, (group, data) in zip(missing, wave, strict=True):
                if group != member or data is None:
                    return False
                if not data:
                    continue  # Oversized syntax stays on the owner.
                try:
                    markers: dict[int, str] = {}
                    declarations = InterfaceIndex(data).decode_all(markers)
                except (ValueError, OverflowError, RecursionError):
                    continue
                if not markers:
                    owned[member] = declarations
        return True

    def try_incremental(
        self,
        store: ModuleUnitStore,
        context: str,
        source: ResolvedSource,
        filename: str,
        options: CompilerOptions,
        input_path: str | None,
        profile: dict[str, float] | None,
    ) -> ModularCompileAttempt:
        miss = ModularCompileAttempt()
        self.input_scan = None
        if (
            not source.strict_imports
            or source.stdlib_source
            or not options.use_cache
            or options.stdlib_archive is not None
            or isinstance(store, DisabledModuleUnitStore)
            or options.output is not CompilerOutput.C
        ):
            return miss
        force_always = bool(os.environ.get("BTRC_MODULAR_ANALYSIS_ALWAYS"))
        prior_gen = self._load_latest_generation(store, context, source.root_source_path, input_path, incremental=True)
        if prior_gen is None and not force_always:
            return miss
        if prior_gen is not None and prior_gen.qualified_names and not force_always:
            return miss

        self.input_scan = scan = ModularGroupScan(source, options.module_jobs, profile, prior_gen)
        if not scan.topo_order or len(scan.topo_order) >= ProgramInterface.MAX_SNAPSHOT_GROUPS:
            return miss

        inputs = ModularAnalysisInputs(scan, prior_gen)
        prior_group_rows = inputs.rows
        prior_group_records = inputs.records
        independent = inputs.independent_frontier()
        if prior_gen is not None:
            changed_sources = len(inputs.changed)
            if not force_always and (
                (changed_sources > 0 and len(scan.topo_order) < 2)
                or (changed_sources >= len(scan.topo_order))
                or (not independent and changed_sources > 2 and changed_sources * 4 > len(scan.topo_order))
            ):
                return miss
            if len(prior_gen.group_records) != len(prior_gen.group_rows):
                return miss

        records: dict[str, ModularGroupRecord] = {}
        analyzed_groups: dict[str, ModularAnalyzedGroup] = {}
        reverted_groups: dict[str, str] = {}
        changed_providers: set[str] = set()
        projected_changes: dict[str, set[str]] = {}
        btri_cache: dict[str, InterfaceIndex] = {}
        effects_by_group: dict[str, ModularImportedEffects] = {}
        fresh_summaries: dict[str, list[CallableSummary]] = {}
        analyzed_count = 0
        reused_count = 0
        early_cutoff_count = 0

        all_extra_preproc: list[tuple[str, str]] = []
        qual_owner_by_name: dict[str, str] = {}
        has_qual_collision = False
        if prior_gen is not None:
            for prec in prior_gen.group_records:
                for pf, pt in zip(prec.preproc_files, prec.preproc_texts):
                    all_extra_preproc.append((pf, pt))
                for qn, qf in zip(prec.qualifiable_names, prec.qualifiable_files):
                    if qn in qual_owner_by_name and qual_owner_by_name[qn] != qf:
                        has_qual_collision = True
                    qual_owner_by_name[qn] = qf
        if has_qual_collision and not force_always:
            return miss

        unreached_stdlib_set = frozenset(prior_gen.program_unreached_stdlib) if prior_gen is not None else frozenset()
        prior_generic_set = frozenset(prior_gen.program_generic_instances) if prior_gen is not None else frozenset()
        stdlib_symbols = None
        owner_index: ModularVisibilityIndex | None = None
        stdlib_owners: dict[str, bool] = {}
        native_index: ModularNativeIndex | None = None

        def native_row(pos: int) -> Any:
            decl = source.native_declarations[pos]
            origin = getattr(decl, "source_file", None)
            if isinstance(origin, (NativeHeaderSource, NativeGeneratedSource)):
                origin.stdlib_owned = self.frontend._compiler_resolved_stdlib_import(source, str(origin), stdlib_owners)
            return decl

        start_analyze = time.perf_counter() if profile is not None else 0.0
        package_hits = 0
        local_hits = 0
        stdlib_hits = 0
        sdk: PrebuiltStdlib | None = None
        sdk_context = ""
        syntax_store = store
        snapshots = ModularSyntaxSnapshots()
        # Scoped readers require both the same selection as the previous
        # generation and the exact current response for each selected owner.
        # Only source declarations are restored. Native rows are projected
        # from this invocation before visibility and semantic analysis.
        if (
            prior_gen is not None
            and prior_gen.native_identity
            and source.native_plan.bindings
            and prior_gen.native_identity == source.native_cache_identity
        ):
            for group, value in scan.native_digests.items():
                row = prior_group_rows.get(group)
                if row is not None and row.native_digest == value and len(value) == 64:
                    snapshots.bindings.add(group)
        pending_packages: dict[str, bytes] = {}
        package_mentions: dict[str, tuple[str, ...]] = {}
        checked_wrappers: set[str] = set()
        remaining = ProgramInterface.MAX_SNAPSHOT_BYTES

        def cached_declarations(group: str, *, imported: bool = False) -> list[Any] | None:
            nonlocal package_hits, stdlib_hits, local_hits
            # Prior membership is a lookup hint only. Validate the current source,
            # edges and context and never share a tree between analyzer passes.
            before = prior_group_rows.get(group)
            local = imported and sdk is not None and group not in sdk.stdlib
            if (
                before is not None
                and snapshots.accepts(scan, group)
                and not options.debug
                and (before.package_syntax or local or (sdk is not None and group in sdk.stdlib))
            ):
                if before.package_syntax or local:
                    key = PrebuiltStdlib.package_key(scan, context, group)
                    kind = PrebuiltStdlib.PACKAGE_KIND
                else:
                    key = sdk._interface_key(group, sdk_context)
                    kind = PrebuiltStdlib.INTERFACE_KIND
                try:
                    cached = PrebuiltStdlib.read_interface(
                        syntax_store,
                        scan,
                        group,
                        key,
                        kind,
                        input_path,
                        snapshots,
                        allow_store=before.source_digest == scan.source_digests[group],
                    )
                except ValueError, OSError, RecursionError, OverflowError:
                    cached = None
                if cached is not None:
                    if group in snapshots.bindings:
                        snapshots.binding_hits += 1
                    if before.package_syntax:
                        package_hits += 1
                    elif local:
                        local_hits += 1
                    else:
                        stdlib_hits += 1
                    return cached
            return None

        # Retire proven hits on the first pass. A consumer of untouched
        # entries must not split a wave of real callers on either side.
        work = inputs.work_order(independent)
        affected: set[str] = set()
        scoped_entries = ModularEntryIndex()
        pending_owned: dict[str, list[Any]] = {}
        singleton_until = 0
        cursor = 0
        while cursor < len(work):
            deferred = cursor >= len(scan.topo_order)
            grp = work[cursor]
            cursor += 1
            prev_rec = prior_group_records.get(grp)
            prev_needs_foreign = prev_rec.needs_foreign_bodies if prev_rec is not None else False
            # A stable inventory permits a precise lookup once its dependencies
            # have current records. Structural changes retain the broad batch.
            broad_change = deferred and any(
                dep not in projected_changes and dep in scan.reached[grp] for dep in changed_providers
            )
            akey = "" if broad_change else inputs.previous_key(grp, prev_rec)
            if not deferred and not affected.isdisjoint(scan.outgoing[grp]):
                affected.add(grp)
                if not akey:
                    work.append(grp)
                    continue
            indexed = None
            if not akey and not broad_change:
                if prev_rec is not None and not prev_needs_foreign:
                    indexed = scoped_entries.scope(grp, scan, records)
                akey = self.group_analysis_key(
                    context, grp, scan, records, prev_needs_foreign, scan.stdlib_source_digest, prev_rec, indexed
                )
            cached_rec: ModularGroupRecord | None = None
            hit_from_store = False
            prow = prior_group_rows.get(grp)
            if akey:
                if prow is not None and prow.analysis_key == akey and prev_rec is not None:
                    cached_rec = prev_rec
                elif not deferred:
                    loaded = store.load_module_unit(akey, input_path)
                    if loaded is not None and loaded[0] == ModularGroupRecord.RECORD_KIND:
                        cached_rec = ModularGroupRecord.from_text(loaded[1])
                        hit_from_store = cached_rec is not None
            if (
                cached_rec is not None
                and cached_rec.btri_digest
                and cached_rec.btrs_digest
                and cached_rec.needs_foreign_bodies == prev_needs_foreign
            ):
                can_reuse_cached = True
                if hit_from_store and prior_gen is not None:
                    if (
                        prow is None
                        or prow.shards < 1
                        or cached_rec.group != grp
                        or cached_rec.source_digest != scan.source_digests[grp]
                        or cached_rec.native_digest != scan.native_digests.get(grp, "")
                        or cached_rec.interface_content_hash != prow.interface_content_hash
                        or cached_rec.header_hash != prow.header_hash
                        or (
                            prow.shards > 1
                            and (
                                prev_rec is None
                                or not inputs.same_reads(prev_rec, cached_rec)
                                or cached_rec.btrs_digest != prow.btrs_digest
                            )
                        )
                    ):
                        can_reuse_cached = False
                if can_reuse_cached:
                    records[grp] = cached_rec
                    if owner_index is not None and hit_from_store and prev_rec is not None:
                        owner_index.retire(grp, prev_rec, cached_rec)
                    inputs.retire(grp, cached_rec)
                    reused_count += 1
                    if prow is not None and grp in inputs.dependency_edits:
                        early_cutoff_count += 1
                    if hit_from_store and prior_gen is not None:
                        reverted_groups[grp] = akey
                    continue

            # A shared analysis can only consume confirmed misses. Stop at the
            # first possible cutoff, including a sibling with a cached revert.
            batch = [grp]
            lookup_keys = {grp: akey}
            batchable = cursor > singleton_until
            if batchable and deferred and changed_providers and prev_rec is not None and not prev_needs_foreign:
                while cursor < len(work):
                    name = work[cursor]
                    candidate = prior_group_records.get(name)
                    if candidate is None or candidate.needs_foreign_bodies:
                        break
                    if not any(
                        dep in scan.reached[name]
                        and (dep not in projected_changes or not projected_changes[dep].isdisjoint(candidate.used_entries))
                        for dep in changed_providers
                    ):
                        break
                    batch.append(name)
                    cursor += 1
            elif batchable and not deferred and len(inputs.changed) > 1 and inputs.independent_edit(grp):
                imports = scan.outgoing[grp] - {grp}
                while cursor < len(scan.topo_order):
                    name = work[cursor]
                    if not inputs.independent_edit(name) or scan.outgoing[name] - {name} != imports:
                        break
                    key = self.group_analysis_key(
                        context, name, scan, records, False, scan.stdlib_source_digest, prior_group_records[name]
                    )
                    if not key or store.load_module_unit(key, input_path) is not None:
                        break
                    lookup_keys[name] = key
                    batch.append(name)
                    cursor += 1
            reached = {dep for member in batch for dep in scan.reached[member]}
            active_files = frozenset(fid for member in batch for fid in scan.files_by_group[member])
            # Cache reads, counters and retained nodes belong to the owner.
            # Merge by batch position, regardless of which group was cached.
            available: dict[str, list[Any]] = {}
            missing: list[str] = []
            for member in batch:
                saved = pending_owned.pop(member, None)
                if saved is None:
                    saved = cached_declarations(member)
                if saved is None:
                    missing.append(member)
                else:
                    available[member] = saved
            if not self._parse_ready_groups(
                missing, available, source, scan, filename, options.module_jobs, profile
            ):
                return miss
            try:
                owned = {
                    member: available[member]
                    if member in available
                    else list(self._parse_single_group(member, source, scan, filename).declarations)
                    for member in batch
                }
            except (LexerError, ParseError, RecursionError) as err:
                if len(batch) > 1:
                    return miss
                return ModularCompileAttempt(
                    True,
                    self._result(source, options, profile, failure=self._failure_for(err)),
                    analyzed_count,
                    reused_count,
                    early_cutoff_count,
                )
            own_decls = [decl for declarations in owned.values() for decl in declarations]
            needs_foreign = self.declarations_need_foreign_bodies(own_decls)
            own_has_realtime = False
            for d in own_decls:
                if isinstance(d, FunctionDecl) and (d.is_realtime or d.dsp_mode == "elementwise"):
                    own_has_realtime = True
                    break
                if isinstance(d, ClassDecl):
                    if any(
                        isinstance(m, MethodDecl) and (m.is_realtime or m.dsp_mode == "elementwise") for m in d.members
                    ):
                        own_has_realtime = True
                        break

            closure_natives: list[Any] = []
            coalesced_names: set[str] = set()
            visible_rows: list[int] = []
            if source.native_declarations:
                if native_index is None:
                    native_index = ModularNativeIndex(source, scan)
                visible_rows = native_index.visible(reached)
                for pos in visible_rows:
                    decl = native_row(pos)
                    origin = getattr(decl, "source_file", None)
                    closure_natives.append(decl)
                    if isinstance(origin, NativeHeaderSource):
                        if origin.coalesced:
                            coalesced_names.add(decl.alias if isinstance(decl, TypedefDecl) else decl.name)
                        if own_has_realtime and origin.invocation:
                            needs_foreign = True

            if needs_foreign and len(batch) > 1:
                # A new body reader cannot inherit a sibling's foreign imports.
                # No semantic state has been mutated yet, so retain the syntax
                # and retry these owners individually, with exact key lookups.
                pending_owned.update(owned)
                singleton_until = cursor
                cursor -= len(batch)
                if profile is not None:
                    profile[f"m2-split={len(batch)}"] = 0.0
                continue
            if len(batch) > 1 and profile is not None:
                phase = "m2-batch" if deferred else "m2-siblings"
                profile[f"{phase}={len(batch)}"] = 0.0
            # Forcing group analysis cannot make a previously elided body valid.
            if unreached_stdlib_set:
                mentioned: set[str] = set()
                for d in own_decls:
                    StdlibReachability.mentioned_names(d, mentioned)
                if mentioned & unreached_stdlib_set:
                    return miss

            elided_bodies: dict[int, str] = {}
            effects = ModularImportedEffects()
            combined_source_decls: list[Any] = []

            # Body readers cannot use an elided semantic record. Decode the
            # same complete SDK syntax as a cold application, without a new
            # source scan or sharing mutable nodes between analysis batches.
            if needs_foreign and sdk is None and not options.debug:
                sdk = PrebuiltStdlib(source, self.frontend, scan=scan)
                sdk_context = sdk.syntax_context(options)
                select_seed = getattr(store, "with_module_seed", None)
                if sdk.candidates and select_seed is not None:
                    syntax_store = select_seed(self.frontend.stdlib.directory())

            for dep in sorted(reached):
                if dep in owned:
                    continue
                dep_rec = records.get(dep)
                if dep_rec is None:
                    return miss
                if needs_foreign:
                    try:
                        live = cached_declarations(dep, imported=True)
                        if live is None:
                            live = list(self._parse_single_group(dep, source, scan, filename).declarations)
                    except LexerError, ParseError, RecursionError:
                        return miss
                    if sdk is not None and dep not in sdk.stdlib:
                        remaining = PrebuiltStdlib.retain_package(
                            scan, dep, live, context, snapshots, pending_packages, remaining
                        )
                    elif sdk is not None:
                        remaining = sdk.retain_missing_syntax(dep, live, sdk_context, snapshots, remaining)
                    combined_source_decls.extend(live)
                    continue
                # Reuse the verified table, line map and source order. The
                # analyzer mutates declarations, so decode fresh nodes per batch.
                try:
                    idx = btri_cache.get(dep)
                    if idx is None:
                        fresh = analyzed_groups.get(dep)
                        if fresh is not None:
                            idx = InterfaceIndex(fresh.btri_bytes, line_map=scan.line_numbers.merged(dep))
                        else:
                            idx = scan.interface_reads.read(store, dep, dep_rec.btri_digest, input_path, remember=True)
                        btri_cache[dep] = idx
                    combined_source_decls.extend(idx.decode_all(elided_bodies))
                except ValueError, OSError:
                    return miss
                if dep not in effects_by_group:
                    provider = ModularImportedEffects()
                    if dep in fresh_summaries:
                        provider.add(fresh_summaries.pop(dep))
                    else:
                        try:
                            btrs_data = ProgramInterface.load_binary(
                                store,
                                ModularGroupRecord.BTRS_KIND,
                                "group:" + dep,
                                dep_rec.btrs_digest,
                                ProgramInterface.MAX_SNAPSHOT_BYTES,
                                input_path,
                            )
                            provider.add(SummaryFile.read(btrs_data))
                        except ValueError, OSError:
                            return miss
                    effects_by_group[dep] = provider
                effects.merge(effects_by_group[dep])

            combined_source_decls.extend(own_decls)
            combined_source_decls.sort(key=lambda d: getattr(d, "line", 0))
            self.frontend._stamp_declaration_files(combined_source_decls, source, "combined", stdlib_owners)

            sub_program = Program(declarations=list(closure_natives) + combined_source_decls)

            try:
                self.frontend.verify_tests(
                    sub_program,
                    source,
                    extra_directives=all_extra_preproc,
                    active_files=active_files,
                )
                if stdlib_symbols is None:
                    stdlib_symbols = self.frontend.stdlib.symbol_files()
                if owner_index is None and any(group not in reached for group in prior_group_records):
                    owner_index = ModularVisibilityIndex(prior_group_records, records)
                visibility = ImportVisibilityChecker(
                    sub_program,
                    source.provenance,
                    source.graph,
                    external_symbol_files=stdlib_symbols,
                    grouped_symbols=owner_index.symbols if owner_index is not None else None,
                    grouped_types=owner_index.types if owner_index is not None else None,
                    reached=reached,
                    disabled_prelude_files=self.frontend.stdlib.prelude_files() if source.prelude_disabled else (),
                )
                qualified = PackageQualifiedTypes(visibility)
                errors = visibility.check(active_files=active_files) or qualified.apply()
                if errors:
                    raise FrontendVisibilityError(errors)
                if qualified.summary and not force_always:
                    return miss
            except (FrontendVisibilityError, PreprocessorConditionalError, RecursionError) as err:
                if len(batch) > 1:
                    return miss
                return ModularCompileAttempt(
                    True,
                    self._result(source, options, profile, failure=self._failure_for(err)),
                    analyzed_count,
                    reused_count,
                    early_cutoff_count,
                )

            # Visibility uses the actual imports. Semantics needs their canonical
            # declarations even when a sibling owns the combined native adapter.
            if coalesced_names and native_index is not None:
                selected = [native_row(pos) for pos in native_index.semantic(visible_rows, coalesced_names)]
                sub_program.declarations = selected + combined_source_decls
            own_is_stdlib = any(isinstance(getattr(d, "source_file", None), CompilerStdlibSource) for d in own_decls)
            # Python captures signatures before semantic mutation. Finish the
            # interface wave before giving the same jobs to body verification.
            prepared_own = dict(
                ProgramInterface.render_groups(
                    batch,
                    lambda member: (member, self.prepare_group_interface(owned[member], scan.line_numbers)),
                    options.module_jobs,
                    profile,
                    "m2-interface",
                )
            )
            if remaining and not options.debug and not qualified.summary:
                for member, declarations in owned.items():
                    before = prior_group_rows.get(member)
                    if (
                        before is not None
                        and before.package_syntax
                        and before.source_digest != scan.source_digests[member]
                        and snapshots.accepts(scan, member)
                    ):
                        remaining = PrebuiltStdlib.retain_package(
                            scan, member, declarations, context, snapshots, pending_packages, remaining
                        )
                        owner = prior_gen.package_owners.get(member) if prior_gen is not None else None
                        if owner and owner.available:
                            names = PrebuiltStdlib.package_mentions(declarations, owner.available)
                            if names is not None:
                                package_mentions[member] = names
                        elif (
                            owner
                            and member in snapshots.bindings
                            and PrebuiltStdlib._mixed_owner(declarations, bound=True)
                        ):
                            checked_wrappers.add(member)
            try:
                analyzed = self._analyze(
                    sub_program,
                    None,
                    source.native_plan.target,
                    verification_runner=ForkedVerificationChecks(options.module_jobs, profile),
                    unsafe=options.unsafe,
                    prune_stdlib=options.dce and not options.stdlib_strict and not own_is_stdlib,
                    report_ui_escapes=options.report_ui_escapes,
                    warn_unmarked_blocking=options.warn_unmarked_blocking,
                    error_unmarked_blocking=options.error_unmarked_blocking,
                    exported_package_files=source.exported_package_files,
                    dsp_only_roots=source.dsp_only_roots,
                    external_blocking_effects=effects.blocking,
                    warn_nullable=options.warn_nullable,
                    summarize=True,
                    elided_bodies=elided_bodies,
                    external_realtime_witnesses=effects.realtime,
                    external_diverges=effects.diverges,
                    external_borrow_only=effects.borrow,
                )
            except RecursionError as err:
                return ModularCompileAttempt(
                    True,
                    self._result(source, options, profile, failure=self._failure_for(err)),
                    analyzed_count,
                    reused_count,
                    early_cutoff_count,
                )

            if analyzed.errors or any(diag.severity == "error" for diag in analyzed.diags):
                # A complete stdlib group can include dormant bodies. Let the
                # application validate the subset that it actually calls.
                if len(batch) > 1 or (own_is_stdlib and options.dce and not options.stdlib_strict):
                    return miss
                diagnostics = tuple(
                    CompilerDiagnostic(d.message, d.line, d.col, d.severity, d.file) for d in analyzed.diags
                )
                diagnosed_errors = sum(d.severity == "error" for d in analyzed.diags)
                diagnostics = diagnostics + tuple(CompilerDiagnostic(m) for m in analyzed.errors[diagnosed_errors:])
                return ModularCompileAttempt(
                    True,
                    self._result(
                        source,
                        options,
                        profile,
                        program=sub_program,
                        analyzed=analyzed,
                        diagnostics=diagnostics,
                    ),
                    analyzed_count,
                    reused_count,
                    early_cutoff_count,
                )

            if prior_gen is not None and not force_always:
                if not prior_generic_set.issuperset(self.canonical_generic_demands(analyzed)):
                    return miss

            # Keep source-only interface records, but include synthetic callback
            # classes in shard layout, cycle rows and weak detach keys.
            shard_decls: dict[str, list[Any]] = {member: [] for member in owned}
            for decl in analyzed.program.declarations:
                owner = scan.groups.group_of(getattr(decl, "source_file", None))
                if owner in shard_decls:
                    shard_decls[owner].append(decl)

            def bind_member(record: ModularGroupRecord) -> str:
                member = record.group
                declarations = owned[member]
                member_index = indexed if member == grp else None
                reads = None
                if not record.preproc_texts:
                    if member_index is None:
                        member_index = scoped_entries.scope(member, scan, records)
                    if member_index is not None:
                        reads = member_index.scoped_reads(record, declarations, scan)
                self._record_uses(record, declarations, prepared_own[member].header, scan, records, reads, member_index)
                before = prior_group_records.get(member)
                key = lookup_keys.get(member, "")
                if key and before is not None and inputs.same_reads(before, record):
                    return key
                return self.group_analysis_key(
                    context,
                    member,
                    scan,
                    records,
                    record.needs_foreign_bodies,
                    scan.stdlib_source_digest,
                    record,
                    member_index,
                )

            def render_member(member: str) -> tuple[ModularGroupRecord, ModularPreparedSummary, str, str]:
                declarations = owned[member]
                summary = ModularPreparedSummary.prepare(declarations, analyzed)
                record, _, _, _ = self.build_group_record(
                    member,
                    scan,
                    declarations,
                    analyzed,
                    source,
                    prepared=prepared_own[member],
                    summary=summary,
                )
                record.needs_foreign_bodies = needs_foreign
                # The worker sees only records retired before this wave. A
                # consumer of a sibling waits for the owner's ordered bind.
                ready = all(dep == member or dep in records for dep in scan.outgoing[member])
                key = bind_member(record) if ready else ""
                return record, summary, key, record.to_text() if key else ""

            # Overlap immutable file writes with the remaining workers.
            # The store can be process-local. Only the owner writes to it,
            # and no lookup key is published until the entire wave succeeds.
            rendered = []
            wave = ProgramInterface.render_groups(batch, render_member, options.module_jobs, profile, "m2-record")
            with closing(wave):
                for member, item in zip(batch, wave, strict=True):
                    record, summary, _, _ = item
                    if record.group != member:
                        return miss
                    ProgramInterface.store_binary(
                        store, ModularGroupRecord.BTRI_KIND, "group:" + member, prepared_own[member].btri, input_path
                    )
                    ProgramInterface.store_binary(
                        store, ModularGroupRecord.BTRS_KIND, "group:" + member, summary.btrs, input_path
                    )
                    rendered.append(item)
            for member, (fresh_rec, summary, fresh_key, payload) in zip(batch, rendered, strict=True):
                declarations = owned[member]
                hdr, btri, btrs = prepared_own[member].header, prepared_own[member].btri, summary.btrs
                if not fresh_key:
                    fresh_key = bind_member(fresh_rec)
                if fresh_key:
                    store.store_module_unit(
                        fresh_key, ModularGroupRecord.RECORD_KIND, payload or fresh_rec.to_text(), input_path
                    )
                records[member] = fresh_rec
                if owner_index is not None and member in prior_group_records:
                    owner_index.retire(member, prior_group_records[member], fresh_rec)
                btri_cache.pop(member, None)
                # A private edit can cut off here without a single reader.
                effects_by_group.pop(member, None)
                fresh_summaries[member] = summary.rows
                analyzed_groups[member] = ModularAnalyzedGroup(
                    member, sub_program, analyzed, shard_decls[member], hdr, fresh_rec, btri, btrs, fresh_key
                )
                analyzed_count += 1

                if prior_gen is not None:
                    prow = prior_group_rows.get(member)
                    if prow is None:
                        if not force_always:
                            return miss
                    else:
                        signature_changed = (
                            prow.interface_content_hash != fresh_rec.interface_content_hash
                            or prow.header_hash != fresh_rec.header_hash
                        )
                        if signature_changed or prow.btrs_digest != fresh_rec.btrs_digest:
                            changed_providers.add(member)
                            affected.add(member)
                            before = prior_group_records.get(member)
                            if signature_changed and before is not None and member in prior_gen.type_argument_groups:
                                analyzed_groups[member].stable_type_arguments = self._same_type_arguments(
                                    before,
                                    fresh_rec,
                                    prior_gen.type_argument_groups[member],
                                    declarations,
                                    prepared_own[member].declaration_hashes,
                                )
                            changed_entries = inputs.changed_entries(before, fresh_rec) if before is not None else None
                            if changed_entries is not None:
                                # A family spread across owners can change overload resolution
                                # outside this provider's own subprogram.
                                if signature_changed and inputs.crosses_owners(member, changed_entries):
                                    return miss
                                projected_changes[member] = changed_entries
                inputs.retire(member, fresh_rec, projected_changes.get(member))

        if profile is not None:
            counts = (
                f"modular-analysis=analyzed:{analyzed_count},reused:{reused_count},early-cutoff:{early_cutoff_count}"
            )
            analysis_mark = f"m2-analyze({counts})"
            profile[analysis_mark] = time.perf_counter() - start_analyze
            if inputs.retained:
                profile[f"m2-retained-keys={inputs.retained}"] = 0.0
            if package_hits:
                profile[f"m2-package-interfaces={package_hits}"] = 0.0
            if local_hits:
                profile[f"m2-local-interfaces={local_hits}"] = 0.0
            if snapshots.binding_hits:
                profile[f"m2-binding-interfaces={snapshots.binding_hits}"] = 0.0
            if stdlib_hits:
                profile[f"m2-stdlib-interfaces={stdlib_hits}"] = 0.0
        if prior_gen is None:
            return miss
        pending_owners = PrebuiltStdlib.refresh_owners(
            prior_gen,
            scan,
            context,
            source.exported_package_files,
            prior_group_records,
            records,
            package_mentions,
            checked_wrappers,
        )
        scoped = self._try_scoped_lowering(
            store,
            context,
            source,
            filename,
            options,
            input_path,
            profile,
            scan,
            prior_gen,
            prior_group_rows,
            prior_group_records,
            records,
            analyzed_groups,
            reverted_groups,
            pending_owners,
        )
        if scoped is not None:
            if profile is not None:
                profile[f"m2-closures={scan.reached.resolved_count}"] = 0.0
            if scoped.successful:
                if sdk is not None:
                    for member, data in sdk.pending_interfaces.items():
                        key = sdk._interface_key(member, sdk_context)
                        sdk.publish_interface(store, member, data, key, sdk.INTERFACE_KIND, input_path)
                for member, data in pending_packages.items():
                    key = PrebuiltStdlib.package_key(scan, context, member)
                    PrebuiltStdlib.publish_interface(store, member, data, key, PrebuiltStdlib.PACKAGE_KIND, input_path)
                if pending_owners:
                    proofs = ModularPackageProofs(scan)
                    proofs.include(set(pending_owners), records)
                    for member, owner in pending_owners.items():
                        PrebuiltStdlib.publish_owner(
                            store,
                            records[member],
                            prior_group_rows[member].shards,
                            owner,
                            input_path,
                            proofs.package_key(records[member], owner.receipt),
                            package=True,
                        )
            return ModularCompileAttempt(True, scoped, analyzed_count, reused_count, early_cutoff_count)
        if profile is not None and not force_always:
            profile.pop(analysis_mark)
            if inputs.retained:
                profile.pop(f"m2-retained-keys={inputs.retained}")
            if package_hits:
                profile.pop(f"m2-package-interfaces={package_hits}")
            if local_hits:
                profile.pop(f"m2-local-interfaces={local_hits}")
            if snapshots.binding_hits:
                profile.pop(f"m2-binding-interfaces={snapshots.binding_hits}")
            if stdlib_hits:
                profile.pop(f"m2-stdlib-interfaces={stdlib_hits}")
        return miss

    @staticmethod
    def _solve_horn_seeded(clauses: Sequence[ErrorClause], seed: set[str]) -> set[str]:
        """Compute the least fixpoint of `clauses` starting from `seed` in linear time."""
        known = set(seed)
        by_premise: dict[str, list[ErrorClause]] = {}
        pending: list[ErrorClause] = []
        for clause in clauses:
            if clause.first in known and clause.second in known:
                pending.append(clause)
            else:
                if clause.first not in known:
                    by_premise.setdefault(clause.first, []).append(clause)
                if clause.second not in known and clause.second != clause.first:
                    by_premise.setdefault(clause.second, []).append(clause)
        while pending:
            clause = pending.pop()
            if clause.head in known:
                continue
            known.add(clause.head)
            for waiting in by_premise.pop(clause.head, ()):
                if waiting.head not in known and waiting.first in known and waiting.second in known:
                    pending.append(waiting)
        return known

    @classmethod
    def _solve_incremental_effects(
        cls,
        store: ModuleUnitStore,
        input_path: str | None,
        prior_gen: ModularGenerationRecord,
        staged_units: Sequence[_ModularStagedUnit],
    ) -> tuple[ErrorEffectSolution, list[str]] | None:
        """Verify and update whole-program error effects across changed staged units without whole-program fallback."""
        changed_groups = {
            su.base_group
            for su in staged_units
            if su.effects.has_raise != su.old_row.has_raise or su.effects.digest != su.old_row.clauses_digest
        }
        prior_atoms = frozenset(prior_gen.program_error_atoms)
        if not changed_groups:
            return ErrorEffectSolution(prior_atoms), list(prior_gen.program_error_atoms)

        changed_units = [su for su in staged_units if su.base_group in changed_groups]
        prior_had_e = "E" in prior_atoms
        any_new_raise = any(su.effects.has_raise for su in changed_units)
        if any_new_raise and not prior_had_e:
            return None
        if prior_had_e and any(su.old_row.has_raise and not su.effects.has_raise for su in changed_units):
            changed_states = {su.state_name for su in changed_units}
            untouched_raise = any(u.has_raise for u in prior_gen.unit_rows if u.state_name not in changed_states)
            if not (any_new_raise or untouched_raise):
                return None

        changed_t_atoms: set[str] = set()
        changed_l_prefixes: set[str] = set()
        old_exports: set[str] = set()
        old_clause_atoms: set[str] = set()
        old_clauses_by_t: dict[str, set[str]] = {}
        new_clauses_by_t: dict[str, set[str]] = {}
        old_entry_rows: set[str] = set()
        new_entry_rows: set[str] = set()
        old_ir_clauses: list[ErrorClause] = []
        new_clause_rows: set[str] = set()
        all_new_clauses: list[ErrorClause] = []
        has_old_ir_head = False

        for su in changed_units:
            if not su.old_row.unit_key:
                return None
            loaded = store.load_module_unit(su.old_row.unit_key, input_path)
            if loaded is None:
                return None
            old_rec = ModuleUnitRecord.from_text(loaded[0], loaded[1], su.state_name)
            if old_rec is None:
                return None
            old_exports.update(old_rec.exports)
            for sym in su.effects.symbols:
                changed_t_atoms.add(f"T:{sym}")
                changed_l_prefixes.add(f"L:{sym}#")
            for clause in old_rec.effect_clauses:
                row = clause.row()
                old_clause_atoms.add(clause.head)
                old_clause_atoms.add(clause.first)
                old_clause_atoms.add(clause.second)
                if clause.head.startswith("T:__btrc_entry_"):
                    old_entry_rows.add(row)
                if clause.head.startswith("T:"):
                    changed_t_atoms.add(clause.head)
                    changed_l_prefixes.add("L:" + clause.head[2:] + "#")
                    old_clauses_by_t.setdefault(clause.head, set()).add(row)
                elif clause.head.startswith("L:"):
                    owner_t = "T:" + clause.head[2:].rpartition("#")[0]
                    changed_t_atoms.add(owner_t)
                    changed_l_prefixes.add(clause.head.rpartition("#")[0] + "#")
                    old_clauses_by_t.setdefault(owner_t, set()).add(row)
                elif clause.head == "R" or clause.head.startswith("I:"):
                    has_old_ir_head = True
                    old_ir_clauses.append(clause)
            for clause in su.effects.clauses:
                all_new_clauses.append(clause)
                row = clause.row()
                new_clause_rows.add(row)
                if clause.head.startswith("T:__btrc_entry_"):
                    new_entry_rows.add(row)
                if clause.head.startswith("T:"):
                    changed_t_atoms.add(clause.head)
                    changed_l_prefixes.add("L:" + clause.head[2:] + "#")
                    new_clauses_by_t.setdefault(clause.head, set()).add(row)
                elif clause.head.startswith("L:"):
                    owner_t = "T:" + clause.head[2:].rpartition("#")[0]
                    changed_t_atoms.add(owner_t)
                    changed_l_prefixes.add(clause.head.rpartition("#")[0] + "#")
                    new_clauses_by_t.setdefault(owner_t, set()).add(row)

        if old_entry_rows != new_entry_rows:
            return None
        if prior_had_e:
            all_new_clauses.append(ErrorClause("E", "1"))

        external_seed = {
            atom
            for atom in prior_atoms
            if atom not in changed_t_atoms and not any(atom.startswith(pref) for pref in changed_l_prefixes)
        }
        external_seed.add("1")
        if prior_had_e:
            external_seed.add("E")
        solved = cls._solve_horn_seeded(all_new_clauses, external_seed)
        local_seed = {"1", "E"} if prior_had_e else {"1"}
        solved_local = cls._solve_horn_seeded(all_new_clauses, local_seed)

        for atom in changed_t_atoms & prior_atoms:
            if atom not in solved:
                return None
            if old_clauses_by_t.get(atom, set()) != new_clauses_by_t.get(atom, set()):
                if has_old_ir_head and atom not in solved_local:
                    return None
        for atom in changed_t_atoms - prior_atoms:
            if atom in solved:
                fn_sym = atom[2:]
                if "/" not in fn_sym and (fn_sym in old_exports or atom in old_clause_atoms):
                    return None
        for clause in all_new_clauses:
            if (clause.head == "R" or clause.head.startswith("I:")) and clause.head in solved:
                if clause.head not in prior_atoms:
                    return None
        for clause in old_ir_clauses:
            if clause.head in prior_atoms and clause.row() not in new_clause_rows:
                return None

        next_atoms = sorted(atom for atom in solved if atom != "1")
        return ErrorEffectSolution(frozenset(next_atoms)), next_atoms

    @staticmethod
    def _run_scoped_units(
        staged: Sequence[_ModularStagedUnit],
        jobs: int,
        lower: Callable[[_ModularStagedUnit], _ModularShardEffects | None],
        solve: Callable[[], tuple[ErrorEffectSolution, list[str]] | None],
        finish: Callable[[_ModularStagedUnit, frozenset[str]], _ModularFinishedUnit | None],
        accept: Callable[[_ModularStagedUnit, _ModularFinishedUnit], None],
        profile: dict[str, float] | None,
    ) -> list[str] | None:
        """Lower on any idle worker, solve once, then finish each shard where its IR lives."""

        def handle(request: dict) -> dict:
            try:
                shard = staged[request["index"]]
                if "atoms" in request:
                    return {"unit": finish(shard, request["atoms"])}
                return {"effects": lower(shard)}
            except Exception as error:  # Relay in serial order, including verifier diagnostics.
                return {"ordered_failure": error}

        count = min(jobs, len(staged))
        workers = ForkedModuleUnitWorkers.start(count, handle) if count > 1 else None
        if workers is None:
            for shard in staged:
                if lower(shard) is None:
                    return None
            solved = solve()
            if solved is None:
                return None
            solution, atoms = solved
            for shard in staged:
                unit = finish(shard, solution.project(shard.effects.mentions))
                if unit is None:
                    return None
                accept(shard, unit)
            return atoms
        try:
            if profile is not None:
                profile[f"m2-lower-workers={workers.size}"] = 0.0
            requests = ((-1, {"index": i}) for i in range(len(staged)))
            replies = ModuleUnitCompiler._exchange(workers, requests)
            for shard, (worker, reply) in zip(staged, replies, strict=True):
                if reply["effects"] is None:
                    workers.terminate()
                    return None
                shard.worker = worker
                shard.effects = reply["effects"]
            solved = solve()
            if solved is None:
                workers.terminate()
                return None
            solution, atoms = solved
            if profile is not None:
                profile[f"m2-finish-workers={workers.size}"] = 0.0
            finishes = (
                (shard.worker, {"index": i, "atoms": solution.project(shard.effects.mentions)})
                for i, shard in enumerate(staged)
            )
            replies = ModuleUnitCompiler._exchange(workers, finishes)
            for shard, (_, reply) in zip(staged, replies, strict=True):
                if reply["unit"] is None:
                    workers.terminate()
                    return None
                accept(shard, reply["unit"])
            workers.close()
            return atoms
        except BaseException:
            workers.terminate()
            raise

    def _try_scoped_lowering(
        self,
        store: ModuleUnitStore,
        context: str,
        source: ResolvedSource,
        filename: str,
        options: CompilerOptions,
        input_path: str | None,
        profile: dict[str, float] | None,
        scan: ModularGroupScan,
        prior_gen: ModularGenerationRecord,
        prior_group_rows: Mapping[str, ModularGenGroupRow],
        prior_group_records: Mapping[str, ModularGroupRecord],
        records: Mapping[str, ModularGroupRecord],
        analyzed_groups: Mapping[str, ModularAnalyzedGroup],
        reverted_groups: Mapping[str, str],
        refreshed: Mapping[str, ModularPackageOwner],
    ) -> CompilerResult | None:
        start_lower = time.perf_counter() if profile is not None else 0.0
        if not options.dce:
            return None
        current_order = list(scan.groups.names())
        if current_order != prior_gen.group_order:
            return None
        if prior_gen.stdlib_source_digest != scan.stdlib_source_digest:
            return None
        if prior_gen.file_order_digest != scan.file_order_digest:
            return None
        effective_native_id = (source.native_cache_identity or "") if source.native_plan.bindings else ""
        if prior_gen.native_identity != effective_native_id or prior_gen.qualified_names:
            return None

        unit_by_state: dict[str, ModularGenUnitRow] = {}
        unit_by_group: dict[str, ModularGenUnitRow] = {}
        rows_by_base: dict[str, list[ModularGenUnitRow]] = {}
        instance_ref_counts: dict[str, int] = {}
        for urow in prior_gen.unit_rows:
            unit_by_state[urow.state_name] = urow
            rows_by_base.setdefault(urow.base_group, []).append(urow)
            if urow.state_name == urow.base_group:
                unit_by_group[urow.base_group] = urow
            if urow.base_group not in analyzed_groups and urow.base_group not in reverted_groups:
                for consulted in urow.consulted_sources:
                    if consulted in analyzed_groups or consulted in reverted_groups:
                        return None
            for iref in urow.instance_refs:
                instance_ref_counts[iref] = instance_ref_counts.get(iref, 0) + 1

        prior_weak_set = frozenset(prior_gen.program_weak_targets)
        prior_cyc_rt_set = frozenset(prior_gen.program_cyclable_runtime_types)
        prior_vis_set = frozenset(prior_gen.program_visitor_types)
        inherited_visitors = frozenset(
            row.removeprefix("@visitor:")
            for rows in prior_gen.cycle_rows.values()
            for row in rows
            if row.startswith("@visitor:")
        )
        prior_kept_inst_set = frozenset(prior_gen.program_kept_instances)
        prior_lexical_set = set(prior_gen.program_lexical_type_names)
        next_lexical_set = set(prior_lexical_set)

        sig_changed_groups: set[str] = set()
        cycles_by_program: dict[int, CycleMetadata] = {}
        method_shards: dict[int, MethodShardPlan] = {}
        for grp, ag in analyzed_groups.items():
            if grp not in prior_group_rows or grp not in prior_group_records:
                return None
            shards = prior_group_rows[grp].shards
            if shards < 1 or len(rows_by_base.get(grp, ())) != shards:
                return None
            for shard in range(shards):
                sname = grp if shard == 0 else f"{grp}#shard:{shard}"
                if sname not in unit_by_state:
                    return None
            work = ModuleShardWork()
            for decl in ag.own_declarations:
                if not isinstance(getattr(decl, "source_file", None), NativeHeaderSource):
                    work.add(decl)
            if work.generic or work.shard_count() != shards:
                return None
            if shards > 1:
                work.place(shards, method_shards)
            old_rec = prior_group_records[grp]
            new_rec = ag.record
            is_sig_changed = (
                new_rec.interface_content_hash != old_rec.interface_content_hash
                or new_rec.header_hash != old_rec.header_hash
            )
            if is_sig_changed:
                sig_changed_groups.add(grp)
            if (
                new_rec.has_main_entry != old_rec.has_main_entry
                or new_rec.has_realtime_safe != old_rec.has_realtime_safe
                or old_rec.has_pruned_bodies
                or new_rec.has_pruned_bodies
                or new_rec.exports != old_rec.exports
                or new_rec.preproc_texts != old_rec.preproc_texts
            ):
                return None
            if new_rec.weak_targets != old_rec.weak_targets:
                return None
            old_type_set = set(old_rec.type_names)
            new_type_set = set(new_rec.type_names)
            for tname in old_type_set:
                if tname not in new_type_set:
                    if not tname or tname[0].islower():
                        return None
                    if not any(og != grp and tname in orec.type_names for og, orec in prior_group_records.items()):
                        next_lexical_set.discard(tname)
            for tname in new_type_set:
                if tname not in prior_lexical_set:
                    if not tname or tname[0].islower():
                        return None
                    next_lexical_set.add(tname)
            program_id = id(ag.sub_program)
            if program_id not in cycles_by_program:
                cycles_g = self._cycle_metadata(ag.analyzed)
                for cname, info in ag.analyzed.class_table.items():
                    if info.generic_params:
                        continue
                    if cycles_g.emitted_has_visitor(cname) != (cname in prior_vis_set):
                        return None
                    if cycles_g.emitted_may_cycle(cname) and cname not in prior_cyc_rt_set:
                        return None
                for base, insts in ag.analyzed.generic_instances.items():
                    info = ag.analyzed.class_table.get(base)
                    if info is None or not info.generic_params:
                        continue
                    for args in insts:
                        mangled = self.type_identity.specialization_symbol(base, args)
                        if cycles_g.generic_instance_needs_visitor(base, list(args)) != (mangled in prior_vis_set):
                            return None
                cycles_by_program[program_id] = cycles_g
            cycles_g = cycles_by_program[program_id]
            if is_sig_changed:
                for decl in ag.own_declarations:
                    if isinstance(decl, ClassDecl) and not decl.generic_params and not decl.is_aspect:
                        if cycles_g.emitted_may_cycle(decl.name) != (decl.name in prior_cyc_rt_set):
                            return None

        # A sibling can acquire effects without a signature edit. Require a
        # stable argument entry, including all constructor and method effects,
        # even when undo restores a previously cached owner.
        for grp, arguments in prior_gen.type_argument_groups.items():
            if grp not in analyzed_groups and grp not in reverted_groups:
                continue
            before, after = prior_group_records.get(grp), records.get(grp)
            if before is None or after is None:
                return None
            # The source text of a class field can stay identical while a
            # nested record changes in the package that declares it.
            changed = before.btrs_digest != after.btrs_digest or (
                bool(before.entry_shape) and before.entry_hashes != after.entry_hashes
            )
            if changed and not ModularAnalysisInputs.stable_record_arguments(before, after, arguments):
                return None
            if grp in sig_changed_groups and not analyzed_groups[grp].stable_type_arguments:
                return None

        primary_text = self.load_text_blob(store, prior_gen.primary_key, prior_gen.primary_digest, input_path)
        if primary_text is None:
            return None
        primary_tokens = frozenset(IROptimizer.identifier_tokens(primary_text)) if sig_changed_groups else frozenset()

        if len(prior_gen.shard_flags) != 3:
            return None
        unit_context = ModuleUnitCompiler._cache_context(
            options,
            source.native_plan.target.label,
            source.native_plan.preprocessor_definitions(),
            prior_gen.shard_flags[2],
        )
        source_map = source.source_map(split_spaces=False)
        native_defines = source.native_plan.preprocessor_definitions()
        unavailable_hosted = HOSTED_ABI.platform_unavailable_names(source.native_plan.target.label)

        updated_unit_rows: dict[str, ModularGenUnitRow] = {}
        updated_unit_texts: dict[str, str] = {}
        updated_header_texts: dict[str, str] = {}
        pending_headers: list[tuple[str, str]] = []
        pending_units: list[tuple[str, str, str, str, str]] = []
        releases_delta = 0
        helper_deltas: dict[str, int] = {}
        instance_ref_deltas: dict[str, int] = {}

        # Build the set of groups that currently have headers from the prior generation.
        groups_with_header_set: set[str] = set()
        for urow in prior_gen.unit_rows:
            if urow.state_name == urow.base_group:
                expected_hdr = ModularHeaderIndex.group_header_name(urow.base_group)
                if any(h[0] == expected_hdr for h in urow.headers):
                    groups_with_header_set.add(urow.base_group)
        empty_groups = frozenset(g for g in current_order if g not in groups_with_header_set)

        for grp in reverted_groups:
            if grp not in prior_group_rows or grp not in prior_group_records or grp not in unit_by_group:
                return None
            if len(rows_by_base.get(grp, ())) != prior_group_rows[grp].shards:
                return None
            old_rec = prior_group_records[grp]
            new_rec = records.get(grp)
            if new_rec is None:
                return None
            if (
                new_rec.interface_content_hash != old_rec.interface_content_hash
                or new_rec.header_hash != old_rec.header_hash
                or new_rec.has_main_entry != old_rec.has_main_entry
                or new_rec.has_realtime_safe != old_rec.has_realtime_safe
                or old_rec.has_pruned_bodies
                or new_rec.has_pruned_bodies
                or new_rec.exports != old_rec.exports
                or new_rec.preproc_texts != old_rec.preproc_texts
            ):
                return None
            if new_rec.weak_targets != old_rec.weak_targets:
                return None

        # Reconstruct the very same content key as the whole-program pass.
        # A signature edit can reanalyze a consumer without changing any bytes
        # that were used to lower it, including when undo restores an old key.
        interfaces = dict(prior_gen.interface_digests)
        cycles = dict(prior_gen.cycle_rows)
        for grp, changed in analyzed_groups.items():
            if grp in sig_changed_groups:
                if changed.own_declarations:
                    interfaces["group:" + grp] = changed.record.header_hash
                else:
                    interfaces.pop("group:" + grp, None)
            previous_rows = cycles.get(grp, ())
            local_rows: list[str] = []
            for decl in changed.own_declarations:
                if isinstance(decl, ClassDecl) and not decl.generic_params and not decl.is_aspect:
                    local_rows.append(f"{decl.name}:{int(decl.name in prior_vis_set)}")
                if hierarchy := ModuleUnitCompiler.hierarchy_row(decl):
                    local_rows.append(hierarchy)
            # Changing an inheritance edge can affect an untouched base's users.
            # Rebuild the graph first, then let the shard keys select affected units.
            if [r for r in local_rows if r.startswith("@bases:")] != [
                r for r in previous_rows if r.startswith("@bases:")
            ]:
                return None
            rows = (*local_rows, *(r for r in previous_rows if r.startswith("@visitor:")))
            # Body-only edits can change the callback classes included in
            # untouched importers' keys without changing a source signature.
            if grp not in sig_changed_groups and cycles.get(grp, ()) != rows:
                return None
            if rows:
                cycles[grp] = rows
            else:
                cycles.pop(grp, None)

        scope_ids: dict[str, str] = {}
        shard_digests: dict[str, str] = {}
        unit_keys: dict[str, str] = {}
        cache_hits: set[str] = set()
        cached_reads: dict[str, bool] = {}
        rebound_count = 0
        prior_solution = ErrorEffectSolution(frozenset(prior_gen.program_error_atoms))
        for grp in current_order:
            # A checked package caller can pass the per-entry lookup even
            # though a sibling signature changed its whole-program unit key.
            rebind = grp not in analyzed_groups and grp not in reverted_groups
            if rebind and (grp not in refreshed or not sig_changed_groups):
                continue
            shards = prior_group_rows[grp].shards
            dependencies = frozenset(scan.reached[grp])
            if rebind:
                previous = unit_by_group.get(grp)
                if (
                    previous is None
                    or len(rows_by_base[grp]) != shards
                    or sig_changed_groups.isdisjoint(dependencies)
                    or prior_group_rows[grp].source_digest != scan.source_digests[grp]
                    or any(prior_gen.cycle_rows.get(d, ()) != cycles.get(d, ()) for d in dependencies)
                ):
                    continue
                # The owner proof excludes generics and implicit dispatch.
                # Reconstruct both complete scopes, keeping all shard facts.
                before = ProgramInterface.scoped_interface(
                    dependencies,
                    prior_gen.interface_digests,
                    prior_gen.native_digests,
                    prior_gen.unowned_natives_digest,
                    prior_gen.others_digest,
                )
                digest = previous.shard_program_digest
                if previous.scoped_program_identity != ModuleUnitCompiler.scoped_program_identity(before, digest):
                    continue
                shard_digests[grp] = digest
            elif grp in analyzed_groups:
                ag = analyzed_groups[grp]
                ag.analyzed.weak_target_bases = ag.analyzed.weak_target_bases | prior_weak_set
                shard_digests[grp] = ModuleUnitCompiler.non_generic_shard_digest(
                    grp,
                    dependencies,
                    prior_gen.shard_flags,
                    prior_gen.reach_rows,
                    cycles,
                    prior_gen.native_rows,
                    ModuleUnitCompiler.weak_detach_rows(ag.analyzed, ag.own_declarations),
                )
            else:
                shard_digests[grp] = unit_by_group[grp].shard_program_digest
            interface = ProgramInterface.scoped_interface(
                dependencies,
                interfaces,
                prior_gen.native_digests,
                prior_gen.unowned_natives_digest,
                prior_gen.others_digest,
            )
            scope_ids[grp] = ModuleUnitCompiler.scoped_program_identity(interface, shard_digests[grp])
            restoring = grp in reverted_groups
            if restoring and scope_ids[grp] != unit_by_group[grp].scoped_program_identity:
                return None
            if rebind and scope_ids[grp] == unit_by_group[grp].scoped_program_identity:
                continue

            # Shard zero owns the header used by all its siblings. Only skip
            # lowering once every shard and all its extra inputs have matched.
            candidates: dict[str, ModuleUnitRecord] = {}
            rebound: dict[str, CachedModuleArtifacts] = {}
            expected_header = analyzed_groups[grp].header if grp in analyzed_groups else None
            for shard in range(shards):
                state = grp if shard == 0 else f"{grp}#shard:{shard}"
                key_group = f"{grp}#shard:{shard}/{shards}" if shards > 1 else grp
                unit_keys[state] = ModuleUnitCompiler._cache_key(
                    unit_context, key_group, scan.source_digests[grp], scope_ids[grp]
                )
                if len(candidates) != shard:
                    continue
                old_row = unit_by_state.get(state)
                if old_row is None or old_row.base_group != grp:
                    continue
                # Only an exact historical key can prove the old partition.
                # Its group name binds both the ordinal and the total count.
                # A rebind may copy unchanged bytes. Undo must never do so.
                if rebind or restoring:
                    old_scope = unit_by_group[grp].scoped_program_identity
                    old_key = ModuleUnitCompiler._cache_key(
                        unit_context, key_group, prior_group_rows[grp].source_digest, old_scope
                    )
                    if (
                        old_row.scoped_program_identity != old_scope
                        or old_row.shard_program_digest != shard_digests[grp]
                        or old_row.unit_key != old_key
                    ):
                        continue
                payload = store.load_module_artifacts(unit_keys[state], input_path)
                if payload is None and rebind:
                    payload = store.load_module_artifacts(old_row.unit_key, input_path)
                    if payload is not None:
                        rebound[unit_keys[state]] = payload
                if payload is None:
                    continue
                if expected_header is None:
                    if ProgramInterface.header_digest(payload.interface_header) != records[grp].header_hash:
                        continue
                    expected_header = payload.interface_header
                elif payload.interface_header != expected_header:
                    continue
                candidate = ModuleUnitRecord.from_text(payload.record, payload.text, state)
                if candidate is None or candidate.kept_instances:
                    continue
                if rebind and (
                    ModularTextWriter.sha256_text(payload.text) != old_row.text_digest
                    or candidate.kept != old_row.kept
                    or candidate.uses_program_header != old_row.uses_program_header
                    or candidate.releases_cyclable != old_row.releases_cyclable
                    or candidate.helpers != old_row.helpers
                    or old_row.instance_refs
                    or candidate.graph.instances
                    or candidate.declaration_roots != old_row.module_roots
                    or tuple(sorted(candidate.consulted_sources)) != old_row.consulted_sources
                ):
                    continue
                entries = {name for name in candidate.exports if name.startswith("__btrc_entry_")}
                if (
                    entries != set(prior_gen.program_owned_entries.get(old_row.unit_name, ()))
                    or payload.link_plan_fragment
                    != NativeLinkPlan.module_fragment(old_row.unit_name, candidate.text, candidate.kept)
                    or candidate.has_raise != old_row.has_raise
                    or ModuleUnitCompiler.clauses_digest(candidate.effect_clauses) != old_row.clauses_digest
                    or ModuleUnitCompiler.realtime_digest(candidate.realtime_roots, candidate.realtime_proofs)
                    != old_row.realtime_digest
                    or candidate.program_release != prior_gen.program_releases_cyclable
                    or candidate.defines_entry != old_row.defines_entry
                    or (
                        prior_gen.program_declaration_table
                        and candidate.declaration_table != prior_gen.program_declaration_table
                    )
                    or candidate.pkg_headers != old_row.pkg_headers
                    or (grp not in sig_changed_groups and candidate.headers != old_row.headers)
                    or [(h[0], h[3]) for h in candidate.headers] != [(h[0], h[3]) for h in old_row.headers]
                    or (candidate.uses_program_header and not prior_gen.program_header_key)
                    or any(scan.source_digests.get(cg) != digest for cg, digest in candidate.consulted_sources.items())
                    or any(prior_solution.holds(atom) != value for atom, value in candidate.effect_reads.items())
                ):
                    continue
                candidates[state] = candidate
            if len(candidates) != shards:
                if grp in reverted_groups:
                    return None
                continue
            for key, bundle in rebound.items():
                pending_units.append(
                    (key, bundle.record, bundle.text, bundle.interface_header, bundle.link_plan_fragment)
                )
            rebound_count += len(rebound)
            cache_hits.add(grp)
            for state, rev_rec in candidates.items():
                old_row = unit_by_state[state]
                cached_reads.update(rev_rec.effect_reads)
                if not ModularHeaderIndex.load_cached_headers(rev_rec, store, input_path, updated_header_texts):
                    return None
                for h in rev_rec.helpers:
                    helper_deltas[h] = helper_deltas.get(h, 0) + 1
                for old_h in old_row.helpers:
                    helper_deltas[old_h] = helper_deltas.get(old_h, 0) - 1
                rev_inst_refs = ModuleUnitCompiler.external_instance_refs(rev_rec.graph, prior_kept_inst_set)
                for iref in rev_inst_refs:
                    instance_ref_deltas[iref] = instance_ref_deltas.get(iref, 0) + 1
                for old_ref in old_row.instance_refs:
                    instance_ref_deltas[old_ref] = instance_ref_deltas.get(old_ref, 0) - 1
                if rev_rec.releases_cyclable != old_row.releases_cyclable:
                    releases_delta += 1 if rev_rec.releases_cyclable else -1
                updated_unit_rows[state] = ModularGenUnitRow(
                    state_name=state,
                    base_group=grp,
                    unit_name=old_row.unit_name,
                    unit_key=unit_keys[state],
                    text_digest=old_row.text_digest if rebind else ModularTextWriter.sha256_text(rev_rec.text),
                    kept=rev_rec.kept,
                    scoped_program_identity=scope_ids[grp],
                    shard_program_digest=shard_digests[grp],
                    has_raise=rev_rec.has_raise,
                    clauses_digest=old_row.clauses_digest,
                    releases_cyclable=rev_rec.releases_cyclable,
                    defines_entry=rev_rec.defines_entry,
                    realtime_digest=old_row.realtime_digest,
                    instance_refs=tuple(rev_inst_refs),
                    helpers=tuple(rev_rec.helpers),
                    module_roots=rev_rec.declaration_roots,
                    consulted_sources=tuple(sorted(rev_rec.consulted_sources)),
                    headers=rev_rec.headers,
                    pkg_headers=rev_rec.pkg_headers,
                    uses_program_header=rev_rec.uses_program_header,
                )
                updated_unit_texts[state] = rev_rec.text

        # Plan each miss once. The workers inherit the same program facts and header graph.
        staged_units: list[_ModularStagedUnit] = []
        prior_prog_syms = frozenset(prior_gen.program_header_symbols)
        prior_prog_structs = frozenset(prior_gen.program_header_structs)
        has_prog_hdr = bool(prior_gen.program_header_key)
        reached_frozen = scan.reached
        shared: dict[int, tuple[ProgramLoweringFacts, ModularHeaderIndex]] = {}

        # Match btrcc's group order even if the analysis walk deferred a consumer.
        for grp in current_order:
            if grp not in analyzed_groups or (grp in cache_hits and grp not in sig_changed_groups):
                continue
            ag = analyzed_groups[grp]
            shards = prior_group_rows[grp].shards
            program_id = id(ag.sub_program)
            if program_id in shared:
                facts, header_index = shared[program_id]
            else:
                ag.analyzed.external_lexical_type_names.update(next_lexical_set)
                facts = ProgramLoweringFacts(method_shards=method_shards)
                # As in a cold build, visiting every callable signature for
                # error analysis must not register types in the first shard.
                planner = self._lowerer(
                    ag.analyzed,
                    filename,
                    options,
                    source_map,
                    groups=scan.groups,
                    owned_group="",
                    program_facts=facts,
                    modular_headers=True,
                    native_defines=native_defines,
                )
                self._seed_cycles(planner.cycles, ag.analyzed, self.type_identity, prior_cyc_rt_set, inherited_visitors)
                try:
                    planner.prepare_program_facts()
                    # The adapter bodies live in the unchanged owner. Keep their
                    # signatures for error guards and foreign entry thunks, as in
                    # cold lowering, without publishing sidecars from this scope.
                    if source.native_declarations:
                        _, native_defs = planner.lower_native_sidecars()
                        facts.error_definitions.update(native_defs)
                except CodegenError:
                    return None
                header_index = ModularHeaderIndex(
                    ag.analyzed,
                    source,
                    scan.groups,
                    facts,
                    reached_frozen,
                    native_defines,
                    freestanding=options.freestanding,
                    stdlib_archive=None,
                    program_unit_directives=prior_gen.program_preprocessor,
                    seeded_native_headers=prior_gen.program_native_headers,
                )
                header_index.set_program_header_symbols(prior_prog_syms, has_prog_hdr, prior_prog_structs)
                shared[program_id] = (facts, header_index)
            if grp in sig_changed_groups:
                expected_hdr = ModularHeaderIndex.group_header_name(grp)
                has_inc = f'#include "{expected_hdr}"' in primary_text
                should_inc = (grp not in empty_groups) and bool(
                    primary_tokens & header_index.group_symbols.get(grp, set())
                )
                if has_inc != should_inc:
                    return None
            if grp in cache_hits:
                continue
            # A presence change forces a retry. Until shard zero confirms
            # the old header, siblings can lower against the shared inputs.
            group_own_hdr = "" if grp in empty_groups else ModularHeaderIndex.group_header_name(grp)
            dep_hdrs = header_index.resolve_dep_headers(grp, empty_groups)
            for shard in range(shards):
                state_name = grp if shard == 0 else f"{grp}#shard:{shard}"
                staged_units.append(
                    _ModularStagedUnit(
                        state_name=state_name,
                        base_group=grp,
                        shard_index=shard,
                        shard_count=shards,
                        error_group=ModuleUnitCompiler.unit_name(state_name),
                        old_row=unit_by_state[state_name],
                        ag=ag,
                        facts=facts,
                        header_index=header_index,
                        group_own_hdr=group_own_hdr,
                        dep_hdrs=dep_hdrs,
                    )
                )

        def lower(su: _ModularStagedUnit) -> _ModularShardEffects | None:
            ag, grp = su.ag, su.base_group
            unit_facts = ModuleLoweringFacts()
            unit_lowerer = self._lowerer(
                ag.analyzed,
                filename,
                options,
                source_map,
                groups=scan.groups,
                owned_group=grp,
                program_facts=su.facts,
                unit_facts=unit_facts,
                declarations_elsewhere=True,
                modular_headers=True,
                shard_index=su.shard_index,
                shard_count=su.shard_count,
                native_defines=native_defines,
            )
            self._seed_cycles(
                unit_lowerer.cycles, ag.analyzed, self.type_identity, prior_cyc_rt_set, inherited_visitors
            )
            try:
                unit = unit_lowerer.lower()
            except CodegenError:
                return None
            if unit.native_units:
                return None
            su.header_index.prepare_prologue(unit, grp)
            if su.shard_index == 0:
                su.header_mod, su.header_provided, su.header_exported, is_empty = su.header_index.extract_header_ir(
                    unit, grp
                )
                su.header_pure = su.header_index.header_is_pure(su.header_mod, is_empty, grp)
                su.own_hdr = ModularHeaderIndex.group_header_name(grp) if not is_empty else ""
                if su.own_hdr != su.group_own_hdr or bool(su.own_hdr) != bool(su.old_row.headers):
                    return None
            elif su.old_row.headers:
                return None

            for decl in ag.analyzed.program.declarations:
                origin = getattr(decl, "source_file", None)
                contract = origin.call_contract if isinstance(origin, NativeHeaderSource) else None
                if contract is not None and contract.realtime_safe:
                    unit.realtime_safe_externals.add(decl.name)
                    if contract.adapter_symbol(decl.name) != decl.name:
                        unit.realtime_safe_externals.add("__builtin_trap")

            rt_roots = [fn.name for fn in unit.function_defs if fn.is_realtime]
            if rt_roots or su.old_row.realtime_digest != ModuleUnitCompiler.realtime_digest(rt_roots, {}):
                return None
            su.unit = unit
            su.err_analysis = ErrorEffectAnalysis(unit, self.runtime_catalog, HOSTED_ABI)
            clauses, has_raise, mentions = su.err_analysis.unit_inputs(su.error_group)
            su.graph = ModuleUnitGraph.from_unit(unit, unit_facts)
            symbols = tuple(f"{su.error_group}/{fn.name}" if fn.is_static else fn.name for fn in unit.function_defs)
            su.effects = _ModularShardEffects(
                clauses, has_raise, mentions, symbols, ModuleUnitCompiler.clauses_digest(clauses)
            )
            return su.effects

        def solve() -> tuple[ErrorEffectSolution, list[str]] | None:
            solved = self._solve_incremental_effects(store, input_path, prior_gen, staged_units)
            if solved is None or any(solved[0].holds(atom) != value for atom, value in cached_reads.items()):
                return None
            return solved

        def finish(su: _ModularStagedUnit, atoms: frozenset[str]) -> _ModularFinishedUnit | None:
            grp = su.base_group
            old_row = su.old_row
            unit = su.unit
            unit_scope = su.err_analysis.unit_solution(su.error_group, atoms)
            if su.error_group in prior_gen.program_owned_entries:
                unit_scope.owned_entries = frozenset(prior_gen.program_owned_entries[su.error_group])
            optimizer = IROptimizer(
                unit,
                dce=options.dce,
                runtime_catalog=self.runtime_catalog,
                module_unit=True,
                program_cyclable_release=prior_gen.program_releases_cyclable,
                error_solution=unit_scope,
            )
            optimizer.optimize()
            hosted = IROptimizer.unavailable_hosted_references(unit, unavailable_hosted)
            if hosted:
                return None
            helpers = tuple(sorted(helper.name for helper in unit.helper_decls))
            self._finalize_unit(unit)

            exports = tuple(sorted(fn.name for fn in unit.function_defs if not fn.is_static))
            defines_entry = any(fn.name in ("main", "btrc_main") for fn in unit.function_defs)
            kept = (
                bool(exports)
                or any(not g.is_extern for g in unit.global_decls)
                or bool(unit.gpu_descriptors)
                or any(isinstance(p, IRInclude) and p.header.endswith(".c") for p in unit.preprocessor_decls)
            )
            if defines_entry != old_row.defines_entry:
                return None

            releases_cyclable = IROptimizer.releases_cyclable_values(unit)
            consulted_groups: dict[str, str] = {}
            for cfile in unit.consulted_sources:
                if not isinstance(cfile, str) or not cfile:
                    continue
                cg = scan.groups.group_of(cfile)
                if cg and cg != grp:
                    if cg not in scan.reached[grp]:
                        return None
                    consulted_groups[cg] = scan.source_digests[cg]

            header_text = ""
            rec_headers: tuple[tuple[str, str, str, bool], ...] = ()
            if su.own_hdr and su.header_mod is not None:
                header_text = su.header_index.emit_header(
                    su.header_mod,
                    su.own_hdr,
                    su.dep_hdrs,
                    su.header_exported,
                    self._freestanding_runtime,
                )
                hdigest, hkey = ModularHeaderIndex.header_identity(su.own_hdr, header_text)
                # The whole-program purity decision is reusable only for
                # identical header bytes and identical preprocessor inputs.
                previous = old_row.headers[0]
                if su.header_pure != previous[3] and (
                    su.header_mod.gpu_descriptors
                    or previous[:3] != (su.own_hdr, hdigest, hkey)
                    or su.header_index.prologue_digest() != prior_gen.program_declaration_table
                ):
                    return None
                rec_headers = ((su.own_hdr, hdigest, hkey, previous[3]),)

            text = ""
            uses_program_header = False
            if kept:
                if not old_row.kept and prior_gen.package_headers:
                    return None
                pkg_headers = old_row.pkg_headers
                if options.debug and options.units_prefix is not None:
                    unit.debug_cfile = f"{NativeLinkPlan.output_prefix(options.units_prefix)}.{su.error_group}.c"
                # Restore whole-program user directive ordering so emitted prologues match clean builds byte-for-byte.
                merged_preproc = (
                    [] if grp in su.header_index.closed_groups else list(prior_gen.program_unit_preprocessor)
                )
                for existing in unit.preprocessor_decls:
                    if existing not in merged_preproc:
                        merged_preproc.append(existing)
                unit.preprocessor_decls = merged_preproc
                text, uses_program_header = su.header_index.emit_modular_unit(
                    unit,
                    group=grp,
                    own_header=su.group_own_hdr,
                    dep_headers=su.dep_hdrs,
                    pkg_headers=pkg_headers,
                    empty_groups=empty_groups,
                    header_provided=su.header_provided,
                    is_program_unit=False,
                )
            else:
                pkg_headers = ()
            text_digest = ModularTextWriter.sha256_text(text)

            urec = ModuleUnitRecord(
                group=su.state_name,
                text=text,
                kept=kept,
                exports=exports,
                has_raise=su.effects.has_raise,
                effect_clauses=su.effects.clauses,
                effect_reads=dict(unit_scope.reads),
                releases_cyclable=releases_cyclable,
                defines_entry=defines_entry,
                program_release=prior_gen.program_releases_cyclable,
                helpers=helpers,
                realtime_roots=(),
                realtime_proofs={},
                graph=su.graph,
                kept_instances=frozenset(),
                consulted_sources=consulted_groups,
                declaration_roots=(
                    () if grp in su.header_index.stdlib_groups else ModuleUnitCompiler.module_roots(unit)
                ),
                declaration_digest="",
                declaration_table=su.header_index.group_prologue_digest(grp, prior_gen.program_declaration_table),
                headers=rec_headers,
                pkg_headers=pkg_headers,
                uses_program_header=uses_program_header,
            )
            return _ModularFinishedUnit(urec, urec.to_text(), header_text, text_digest)

        # Keep the cache and all program-wide counts in the owner. Retirement
        # follows the same group and shard order at every worker count.
        def accept(su: _ModularStagedUnit, output: _ModularFinishedUnit) -> None:
            nonlocal releases_delta
            grp, old_row = su.base_group, su.old_row
            urec, rec_text = output.record, output.record_text
            new_refs = ModuleUnitCompiler.external_instance_refs(urec.graph, prior_kept_inst_set)
            for iref in new_refs:
                instance_ref_deltas[iref] = instance_ref_deltas.get(iref, 0) + 1
            for old_ref in old_row.instance_refs:
                instance_ref_deltas[old_ref] = instance_ref_deltas.get(old_ref, 0) - 1
            for h in urec.helpers:
                helper_deltas[h] = helper_deltas.get(h, 0) + 1
            for old_h in old_row.helpers:
                helper_deltas[old_h] = helper_deltas.get(old_h, 0) - 1
            if urec.releases_cyclable != old_row.releases_cyclable:
                releases_delta += 1 if urec.releases_cyclable else -1
            for name, _, key, _ in urec.headers:
                pending_headers.append((key, output.header_text))
                updated_header_texts[name] = output.header_text
            unit_key = unit_keys[su.state_name]
            if rec_text:
                link_fragment = NativeLinkPlan.module_fragment(su.error_group, urec.text, urec.kept)
                pending_units.append((unit_key, rec_text, urec.text, su.ag.header, link_fragment))
            updated_unit_rows[su.state_name] = ModularGenUnitRow(
                state_name=su.state_name,
                base_group=grp,
                unit_name=su.error_group,
                unit_key=unit_key if rec_text else "",
                text_digest=output.text_digest,
                kept=urec.kept,
                scoped_program_identity=scope_ids[grp],
                shard_program_digest=shard_digests[grp],
                has_raise=su.effects.has_raise,
                clauses_digest=su.effects.digest,
                releases_cyclable=urec.releases_cyclable,
                defines_entry=urec.defines_entry,
                realtime_digest=old_row.realtime_digest,
                instance_refs=tuple(new_refs),
                helpers=urec.helpers,
                module_roots=urec.declaration_roots,
                consulted_sources=tuple(sorted(urec.consulted_sources)),
                headers=urec.headers,
                pkg_headers=urec.pkg_headers,
                uses_program_header=urec.uses_program_header,
            )
            updated_unit_texts[su.state_name] = urec.text

        next_program_error_atoms = self._run_scoped_units(
            staged_units, options.module_jobs, lower, solve, finish, accept, profile
        )
        if next_program_error_atoms is None:
            return None

        for h, delta in helper_deltas.items():
            old_cnt = prior_gen.program_helper_counts.get(h, 0)
            new_cnt = old_cnt + delta
            if (old_cnt > 0) != (new_cnt > 0):
                return None
        for iref, delta in instance_ref_deltas.items():
            old_cnt = instance_ref_counts.get(iref, 0)
            new_cnt = old_cnt + delta
            if (old_cnt > 0) != (new_cnt > 0):
                return None

        next_releases_count = prior_gen.releases_cyclable_count + releases_delta
        if (next_releases_count > 0) != prior_gen.program_releases_cyclable:
            return None

        runtime_text = ""
        if prior_gen.runtime_key:
            rt_loaded = self.load_text_blob(store, prior_gen.runtime_key, prior_gen.runtime_digest, input_path)
            if rt_loaded is None:
                return None
            runtime_text = rt_loaded
        out_header_texts: dict[str, str] = dict(updated_header_texts)
        if prior_gen.runtime_header_key:
            rt_hdr_loaded = store.load_module_unit(prior_gen.runtime_header_key, input_path)
            if (
                rt_hdr_loaded is None
                or rt_hdr_loaded[0] != ModularHeaderIndex.HEADER_BLOB_KIND
                or ModularTextWriter.sha256_text(rt_hdr_loaded[1]) != prior_gen.runtime_header_digest
            ):
                return None
            out_header_texts[ModularHeaderIndex.RUNTIME_HEADER] = rt_hdr_loaded[1]
        if prior_gen.program_header_key:
            prog_hdr_loaded = store.load_module_unit(prior_gen.program_header_key, input_path)
            if (
                prog_hdr_loaded is None
                or prog_hdr_loaded[0] != ModularHeaderIndex.HEADER_BLOB_KIND
                or ModularTextWriter.sha256_text(prog_hdr_loaded[1]) != prior_gen.program_header_digest
            ):
                return None
            out_header_texts[ModularHeaderIndex.PROGRAM_HEADER] = prog_hdr_loaded[1]
        for pkg_hdr, members in prior_gen.package_headers.items():
            out_header_texts[pkg_hdr] = CEmitter().emit_package_header(
                ModularHeaderIndex.guard_from_filename(pkg_hdr), members
            )
        restored_gen_units: list[NativeGeneratedUnit] = []
        for gunit in prior_gen.program_generated_units:
            gtext = self.load_text_blob(store, gunit.key, gunit.digest, input_path)
            if gtext is None:
                return None
            restored_gen_units.append(NativeGeneratedUnit(gunit.name, gunit.language, gunit.std, gunit.mode, gtext))

        out_units: list[str] = []
        out_unit_names: list[str] = []
        if runtime_text:
            out_units.append(runtime_text)
            out_unit_names.append(RUNTIME_UNIT_NAME)
        next_unit_rows: list[ModularGenUnitRow] = []
        for urow in prior_gen.unit_rows:
            active = updated_unit_rows.get(urow.state_name, urow)
            next_unit_rows.append(active)
            for hname, hdigest, hkey, _hpure in active.headers:
                if hname in out_header_texts:
                    continue
                hloaded = store.load_module_unit(hkey, input_path)
                if (
                    hloaded is None
                    or hloaded[0] != ModularHeaderIndex.HEADER_BLOB_KIND
                    or ModularTextWriter.sha256_text(hloaded[1]) != hdigest
                ):
                    return None
                out_header_texts[hname] = hloaded[1]
            if not active.kept:
                continue
            if active.state_name in updated_unit_texts:
                out_units.append(updated_unit_texts[active.state_name])
                out_unit_names.append(active.unit_name)
                continue
            if not active.unit_key:
                return None
            loaded_payload = store.load_module_unit(active.unit_key, input_path)
            if loaded_payload is None or ModularTextWriter.sha256_text(loaded_payload[1]) != active.text_digest:
                return None
            out_units.append(loaded_payload[1])
            out_unit_names.append(active.unit_name)

        summary_files: dict[str, bytes] = {}
        if options.summaries_dir is not None:
            summary_files[GroupSummaries.file_name("")] = SummaryFile.write(())
            for grp in current_order:
                if grp in analyzed_groups:
                    summary_files[GroupSummaries.file_name(grp)] = analyzed_groups[grp].btrs_bytes
                else:
                    try:
                        summary_files[GroupSummaries.file_name(grp)] = ProgramInterface.load_binary(
                            store,
                            ModularGroupRecord.BTRS_KIND,
                            "group:" + grp,
                            records[grp].btrs_digest,
                            ProgramInterface.MAX_SNAPSHOT_BYTES,
                            input_path,
                        )
                    except ValueError, OSError:
                        return None

        if analyzed_groups or reverted_groups:
            # A failed scoped attempt must leave no artifacts for the fallback
            # to mistake for units produced by a successful full pass.
            for hkey, header_text in pending_headers:
                store.store_module_unit(hkey, ModularHeaderIndex.HEADER_BLOB_KIND, header_text, input_path)
            for unit_key, rec_text, text, header, link_fragment in pending_units:
                store.store_module_unit(
                    unit_key, rec_text, text, input_path, interface_header=header, link_plan_fragment=link_fragment
                )
            prior_gen.interface_digests = interfaces
            prior_gen.cycle_rows = cycles
            prior_gen.releases_cyclable_count = next_releases_count
            prior_gen.program_error_atoms = next_program_error_atoms
            prior_gen.program_lexical_type_names = sorted(next_lexical_set)
            for h, delta in helper_deltas.items():
                if delta != 0:
                    prior_gen.program_helper_counts[h] = prior_gen.program_helper_counts.get(h, 0) + delta
            next_group_rows: list[ModularGenGroupRow] = []
            next_group_records: list[ModularGroupRecord] = []
            for grow in prior_gen.group_rows:
                if grow.group in analyzed_groups:
                    ag = analyzed_groups[grow.group]
                    nr = ag.record
                    next_group_rows.append(
                        ModularGenGroupRow(
                            grow.group,
                            nr.source_digest,
                            nr.native_digest,
                            ag.analysis_key,
                            nr.btri_digest,
                            nr.btrs_digest,
                            nr.interface_content_hash,
                            nr.header_hash,
                            grow.shards,
                            grow.package_syntax,
                            scan.source_receipts[grow.group],
                        )
                    )
                    next_group_records.append(nr)
                elif grow.group in reverted_groups:
                    nr = records[grow.group]
                    next_group_rows.append(
                        ModularGenGroupRow(
                            grow.group,
                            nr.source_digest,
                            nr.native_digest,
                            reverted_groups[grow.group],
                            nr.btri_digest,
                            nr.btrs_digest,
                            nr.interface_content_hash,
                            nr.header_hash,
                            grow.shards,
                            grow.package_syntax,
                            scan.source_receipts[grow.group],
                        )
                    )
                    next_group_records.append(nr)
                else:
                    next_group_rows.append(grow)
                    next_group_records.append(prior_group_records[grow.group])
            next_gen_text = prior_gen.next_text(next_group_rows, next_group_records, next_unit_rows)
            next_gen_digest = ModularTextWriter.sha256_text(next_gen_text)
            next_gen_key = ProgramInterface.cache_key(
                ModularGenerationRecord.RECORD_KIND, source.root_source_path, next_gen_digest
            )
            store.store_module_unit(next_gen_key, ModularGenerationRecord.RECORD_KIND, next_gen_text, input_path)
            ptr_key = self.latest_pointer_key(context, source.root_source_path)
            store.store_module_unit(
                ptr_key,
                ModularGenerationRecord.LATEST_KIND,
                ProgramInterface.input_receipt(ptr_key, next_gen_digest),
                input_path,
            )

        diagnostics: list[CompilerDiagnostic] = []
        pos_lookup: dict[tuple[str, int], int] | None = None
        for grp in current_order:
            grec = records.get(grp)
            if grec is None or not grec.warnings:
                continue
            if pos_lookup is None:
                pos_lookup = {}
                offset = max(0, len(source.source_positions) - len(scan.user_lines))
                for idx in range(len(scan.user_lines)):
                    pidx = offset + idx
                    if pidx < len(source.source_positions):
                        sfile, sline = source.source_positions[pidx]
                        pos_lookup.setdefault(
                            (source.graph.identity(sfile), sline),
                            scan.stdlib_line_count + idx + 1,
                        )
            for warn in grec.warnings:
                combined_line = pos_lookup.get((source.graph.identity(warn.file), warn.line))
                if combined_line is not None:
                    diagnostics.append(
                        CompilerDiagnostic(
                            warn.message, combined_line, warn.col, severity="warning", file=warn.file, local=False
                        )
                    )
                else:
                    diagnostics.append(
                        CompilerDiagnostic(
                            warn.message, warn.line, warn.col, severity="warning", file=warn.file, local=True
                        )
                    )

        native_plan = source.native_plan
        if prior_gen.program_retained_helpers:
            native_plan = replace(native_plan, retained_runtime_helpers=tuple(prior_gen.program_retained_helpers))
        if restored_gen_units:
            native_plan = replace(native_plan, generated_units=tuple(restored_gen_units))
        if prior_gen.program_exports:
            native_plan = replace(native_plan, exports=tuple(prior_gen.program_exports))
        roots = set(prior_gen.program_module_roots)
        for row in next_unit_rows:
            if row.kept:
                roots.update(row.module_roots)
        native_plan = replace(native_plan, module_roots=tuple(sorted(roots)))
        if out_units and options.units_prefix is not None:
            native_plan = native_plan.with_emitted_units(options.units_prefix, tuple(out_unit_names), tuple(out_units))

        sorted_header_names = tuple(sorted(out_header_texts))
        sorted_headers = tuple(out_header_texts[h] for h in sorted_header_names)
        lowered_groups = analyzed_groups.keys() - cache_hits
        lowered_list = tuple(sorted(lowered_groups))
        reused_list = tuple(sorted(grp for grp in current_order if grp not in lowered_groups))
        if profile is not None:
            profile["m2-scoped-lower"] = time.perf_counter() - start_lower
            if rebound_count:
                profile[f"m2-package-units={rebound_count}"] = 0.0
        return CompilerResult(
            options=options,
            source_bundle=source,
            native_plan=native_plan,
            profile=CompilerResult.profile_snapshot(profile),
            diagnostics=tuple(diagnostics),
            c_source=primary_text,
            c_units=tuple(out_units),
            c_unit_names=tuple(out_unit_names),
            c_headers=sorted_headers,
            c_header_names=sorted_header_names,
            module_units_lowered=lowered_list,
            module_units_reused=reused_list,
            summary_files=summary_files,
        )
