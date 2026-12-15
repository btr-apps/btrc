"""Per-group modular frontend, bottom-up DAG analysis with early cutoff, and scoped incremental lowering (M2).

Mirrors `src/compiler/btrc/pipeline/ModularAnalysis.btrc` with identical flat-text wire format
(`btrc-modgrp-v4` / `btrc-modgen-v9`) and identical cache keys so `btrcpy` and `btrcc` share
modular analysis and unit caches seamlessly.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass, replace
from typing import Any

from ..abi.hosted import HOSTED_ABI
from ..analyzer.exports import ExportAnalyzer
from ..analyzer.ownership import OwnershipAnalyzer
from ..analyzer.program import STRING_CONSTANT_NODES, AnalyzedProgram
from ..analyzer.reachability import PrebuiltStdlibSource, StdlibReachability
from ..analyzer.types import TypeIdentity, TypeSystem
from ..backend.c_emitter import CEmitter
from ..frontend.imports import (
    FrontendVisibilityError,
    ImportVisibilityChecker,
    PackageQualifiedTypes,
)
from ..frontend.native.models import NativeGeneratedSource, NativeHeaderSource
from ..frontend.packages import NativeGeneratedUnit, NativeLinkPlan
from ..frontend.sources import (
    CompilerStdlibSource,
    PreprocessorConditionalError,
    ResolvedSource,
    SourceDependencyGraph,
)
from ..frontend.stage import FrontendStage
from ..ir.lowering.classes import ClassLowerer
from ..ir.lowering.ownership import CycleMetadata, ManagedValueSemantics
from ..ir.lowering.session import ModuleLoweringFacts, ProgramLoweringFacts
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
    DisabledModuleUnitStore,
    GroupLineNumbers,
    ModularGenUnitRow,
    ModularHeaderIndex,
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
    BTRI_KIND = "group-interface-v2"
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
    used_entries: list[str] = field(default_factory=list)
    exposed_entries: list[str] = field(default_factory=list)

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
        w.write_str("btrc-modgrp-v4")
        self.write_to(w)
        return w.finish()

    @classmethod
    def from_text(cls, text: str) -> ModularGroupRecord | None:
        r = ModularTextReader(text)
        if r.read_str() != "btrc-modgrp-v4" or not r.ok:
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


@dataclass
class ModularGenerationRecord:
    """Compact whole-program generation snapshot for M2 modular analysis and scoped incremental lowering."""

    RECORD_KIND = "modular-generation-v2"
    LATEST_KIND = "modular-latest-v2"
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
    type_argument_groups: list[str] = field(default_factory=list)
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

        w.write_str("btrc-modgen-v9")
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
        w.write_strings(self.type_argument_groups)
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
        if r.read_str() != "btrc-modgen-v9" or not r.ok:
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
        rec.type_argument_groups = r.read_strings()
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


@dataclass
class ModularCompileAttempt:
    handled: bool = False
    result: CompilerResult | None = None
    analyzed_count: int = 0
    reused_count: int = 0
    early_cutoff_count: int = 0


@dataclass
class _ModularStagedUnit:
    """One lowered shard held between Phase 1 (lowering), Phase 1.5 (effects), and Phase 2 (finish/emit)."""

    state_name: str
    base_group: str
    shard_index: int
    shard_count: int
    error_group: str
    old_row: ModularGenUnitRow
    ag: ModularAnalyzedGroup
    unit: IRModule
    unit_facts: ModuleLoweringFacts
    header_index: ModularHeaderIndex
    header_mod: IRModule | None
    header_provided: tuple[set[str], ...] | None
    header_exported: frozenset[str]
    header_pure: bool
    own_hdr: str
    group_own_hdr: str
    dep_hdrs: tuple[str, ...]
    err_analysis: ErrorEffectAnalysis
    err_clauses: tuple[ErrorClause, ...]
    has_raise: bool
    err_mentions: frozenset[str]
    new_clauses_digest: str
    graph: ModuleUnitGraph
    new_inst_refs: tuple[str, ...]


class ModularGroupScan:
    """Pre-parse scan of all compilation groups from resolved source lines and dependency edges."""

    def __init__(self, source: ResolvedSource) -> None:
        self.groups = source.graph.compilation_groups(source.root_source_path)
        self.line_numbers = GroupLineNumbers(source, self.groups)
        self.topo_order: list[str] = []
        self.group_of_file: dict[str, str] = {}
        self.file_identity_of: dict[str, str] = {}
        self.files_by_group: dict[str, list[str]] = {grp: [] for grp in self.groups.names()}
        self.source_digests: dict[str, str] = {}
        self.native_digests: dict[str, str] = {}
        self.outgoing: dict[str, set[str]] = {grp: set() for grp in self.groups.names()}
        self.reached: dict[str, set[str]] = {}
        self.import_edge_digests: dict[str, str] = {}
        self.line_spans_by_group: dict[str, list[tuple[int, int]]] = {}
        self.stdlib_source_digest = ModularTextWriter.sha256_text(source.stdlib_source) if source.stdlib_source else ""

        user_lines = source.user_source.split("\n") if source.user_source else []
        stdlib_lines = source.stdlib_source.count("\n") + 1 if source.stdlib_source else 0
        self.stdlib_line_count = stdlib_lines
        self.user_lines = user_lines
        positions = source.source_positions
        pos_offset = max(0, len(positions) - len(user_lines))

        buffers: dict[str, list[bytes]] = {}
        file_order: list[str] = []
        prev_file = ""
        prev_group = ""
        prev_path_bytes = b""
        span_start = -1
        for i, text in enumerate(user_lines):
            pos_idx = pos_offset + i
            if pos_idx >= len(positions):
                continue
            src_file, line_no = positions[pos_idx]
            if src_file != prev_file:
                if prev_group and span_start >= 0:
                    self.line_spans_by_group.setdefault(prev_group, []).append((span_start, i))
                prev_file = src_file
                if src_file not in self.group_of_file:
                    fid = SourceDependencyGraph.canonical_file(src_file)
                    grp = self.groups.group_of(fid)
                    self.group_of_file[src_file] = grp
                    self.group_of_file[fid] = grp
                    self.file_identity_of[src_file] = fid
                    if grp and fid not in self.files_by_group.setdefault(grp, []):
                        self.files_by_group[grp].append(fid)
                prev_group = self.group_of_file[src_file]
                span_start = i if prev_group else -1
                file_order.append(self.file_identity_of[src_file])
                if prev_group:
                    fb = self.file_identity_of[src_file].encode("utf-8", errors="surrogatepass")
                    prev_path_bytes = f"{len(fb)}:".encode("ascii") + fb
            if prev_group:
                lb = str(line_no).encode("ascii")
                tb = text.encode("utf-8", errors="surrogatepass")
                buffers.setdefault(prev_group, []).append(
                    prev_path_bytes + f"{len(lb)}:".encode("ascii") + lb + f"{len(tb)}:".encode("ascii") + tb
                )
        if prev_group and span_start >= 0:
            self.line_spans_by_group.setdefault(prev_group, []).append((span_start, len(user_lines)))
        self.file_order_digest = ModularTextWriter.sha256_text("\n".join(file_order))

        empty_digest = ModularTextWriter.sha256_bytes(b"")
        for grp in self.groups.names():
            chunks = buffers.get(grp)
            self.source_digests[grp] = ModularTextWriter.sha256_bytes(b"".join(chunks)) if chunks else empty_digest

        native_by_group: dict[str, list[tuple[str, str]]] = {}
        for mod_path, digest in source.module_native_digests:
            owner = self.groups.group_of(SourceDependencyGraph.canonical_file(mod_path))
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
        for src_file, edge in source.graph.iter_edges():
            file_id = SourceDependencyGraph.canonical_file(src_file)
            owner = self.groups.group_of(file_id)
            if owner not in self.outgoing:
                continue
            target_id = SourceDependencyGraph.canonical_file(edge.target)
            target_grp = self.groups.group_of(target_id)
            if target_grp in self.outgoing:
                self.outgoing[owner].add(target_grp)
            edge_rows.setdefault(owner, []).append(f"{file_id}\t{target_id}")

        for grp in self.groups.names():
            rows = sorted(edge_rows.get(grp, ()))
            self.import_edge_digests[grp] = ModularTextWriter.sha256_text("\n".join(rows))
            closed = {grp}
            pending = [grp]
            while pending:
                for dep in self.outgoing[pending.pop()]:
                    if dep not in closed:
                        closed.add(dep)
                        pending.append(dep)
            self.reached[grp] = closed

        color: dict[str, int] = {}
        for grp in self.groups.names():
            if grp not in color:
                self._visit_topo(grp, color)

    def invocation_owners(self, source: ResolvedSource) -> set[str]:
        owners: set[str] = set()
        for decl in source.native_declarations:
            origin = getattr(decl, "source_file", None)
            if isinstance(origin, NativeHeaderSource) and origin.invocation:
                owners.add(self.groups.group_of(str(origin)))
        return owners

    def _visit_topo(self, grp: str, color: dict[str, int]) -> None:
        color[grp] = 1
        for dep in sorted(self.outgoing[grp]):
            if dep not in color:
                self._visit_topo(dep, color)
        color[grp] = 2
        self.topo_order.append(grp)


class PrebuiltStdlib:
    """Reuse stdlib owners and complete package syntax across module builds.

    Only stdlib owners can omit bodies. Their dependency keys bind interfaces
    and summaries transitively. A syntax hit still runs every semantic check.
    """

    KIND = "stdlib-prebuilt-v3"
    INTERFACE_KIND = "stdlib-complete-interface-v1"
    PACKAGE_KIND = "package-complete-interface-v1"

    def __init__(self, source: ResolvedSource, frontend: FrontendStage, *, require_reachability: bool = False):
        self.scan = scan = ModularGroupScan(source)
        self._require_reachability = require_reachability
        self.stdlib = {
            group
            for group, files in scan.files_by_group.items()
            if files and all(frontend._compiler_resolved_stdlib_import(source, path) for path in files)
        }
        self.candidates = self.stdlib - scan.native_digests.keys()
        self._inputs: dict[str, str] = {}
        self._analysis_keys: dict[str, str] = {}
        self._mentions: dict[str, tuple[str, ...]] = {}
        self._by_group: dict[str, list[Any]] = {}
        self.verified_summaries: dict[str, ModularPreparedSummary] = {}
        self.retry_groups: frozenset[str] = frozenset()
        self.eligible: set[str] = set()
        self.records: dict[str, ModularGroupRecord] = {}
        self.shards: dict[str, int] = {}
        self.interfaces: dict[str, list[Any]] = {}
        self.package_keys: dict[str, str] = {}
        self.package_hits = 0
        self._store: ModuleUnitStore | None = None
        self._input_path: str | None = None
        self.pending_interfaces: dict[str, bytes] = {}
        self._context = ""
        self._bodies: dict[str, tuple[list[Any], dict[int, str], Sequence[CallableSummary]]] = {}
        self.elided: dict[int, str] = {}
        self.blocking: dict[str, str] = {}
        self.realtime: dict[str, tuple[str, str, tuple[str, ...]]] = {}
        self.diverges: set[str] = set()
        self.borrow: dict[str, frozenset[int]] = {}

    def covered_by_dsp_root(self, roots: Sequence[tuple[str, str]]) -> bool:
        """Keep the full DSP context when a root governs any stdlib declaration."""
        for group in self.stdlib:
            for path in self.scan.files_by_group[group]:
                if any(path == root or path.startswith(os.path.join(root, "")) for _, root in roots):
                    return True
        return False

    @staticmethod
    def _complete(decls: Sequence[Any], *, full_bodies: bool = False) -> bool:
        """Accept source declarations whose BTRI contains every node."""
        for decl in decls:
            if isinstance(decl, (InterfaceDecl, EnumDecl, StructDecl, ast.VarDeclStmt)):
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

    def _direct_classes(self, group: str, required: set[str]) -> bool:
        """Resolve foreign types only after all live and restored declarations are present."""
        if not required:
            return True
        found: set[str] = set()
        for dep in self.scan.reached[group]:
            for decl in self._by_group.get(dep, ()):
                name = decl.alias if isinstance(decl, TypedefDecl) else getattr(decl, "name", "")
                if name not in required:
                    continue
                if (
                    name in found
                    or dep not in self.scan.outgoing[group]
                    or dep not in self.candidates
                    or not isinstance(decl, ClassDecl)
                    or not self._plain_class(decl)
                    or decl.must_close
                ):
                    return False
                found.add(name)
        return found == required

    @staticmethod
    def _owns_bodies(decls: Sequence[Any]) -> bool:
        """Only a group with no template definitions can own all of its bodies.

        Concrete uses of imported templates still need live analysis. A mixed
        owner can have new instance fragments in a later importing app.
        """
        has_body = False
        for decl in decls:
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
                has_body = True
        return has_body and not ModularCompiler.declarations_need_foreign_bodies(decls)

    @staticmethod
    def _elidable(decls: Sequence[Any], required_classes: set[str]) -> bool:
        # No app-dependent dispatch, synthesized bodies, foreign body reads
        # or implicit generic demands may be hidden behind an elided body.
        pending = []
        local_types = {decl.name for decl in decls if isinstance(decl, (ClassDecl, EnumDecl))}
        for decl in decls:
            if isinstance(decl, ast.ImportDecl):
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
        return True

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

    def select(self, declarations: Sequence[Any], prepared: Mapping[str, ModularPreparedInterface]) -> None:
        """Choose identical complete units with or without a writable cache."""
        by_group = self._by_group
        for decl in declarations:
            origin = getattr(decl, "source_file", None)
            group = self.scan.groups.group_of(origin)
            if isinstance(origin, CompilerStdlibSource) or group in self.package_keys:
                by_group.setdefault(group, []).append(decl)
        templates: dict[str, set[str]] = {}
        remaining = ProgramInterface.MAX_SNAPSHOT_BYTES
        for group in self.scan.topo_order:
            if group not in by_group:
                continue
            own = by_group[group]
            if group in self.package_keys:
                if (
                    remaining
                    and group not in self.interfaces
                    and group in prepared
                    and self._complete(own, full_bodies=True)
                ):
                    data = InterfaceFile.write(own, None, line_map=self.scan.line_numbers.relative)
                    if len(data) <= remaining:
                        self.pending_interfaces[group] = data
                        remaining -= len(data)
                continue
            if group not in self.candidates:
                continue
            if group not in self.interfaces and group in prepared and self._complete(own):
                self.pending_interfaces[group] = prepared[group].btri
            if self._require_reachability or not self.scan.reached[group] <= self.stdlib or not self._owns_bodies(own):
                continue
            linked = self.scan.reached[group] - {group} - self.eligible
            if group not in self.records:
                names: set[str] = set()
                if linked:
                    StdlibReachability.mentioned_names(list(own), names)
                self._mentions[group] = tuple(sorted(names))
            mentions = self._mentions[group]
            required_classes: set[str] = set()
            if self._elidable(own, required_classes) and self._direct_classes(group, required_classes):
                for dep in linked:
                    if dep not in templates:
                        templates[dep] = self._template_names(by_group.get(dep, ()))
                if all(templates[dep].isdisjoint(mentions) for dep in linked):
                    self.eligible.add(group)
            # Emit every ordinary owner in full even when it must be analyzed
            # live. Its importers cannot change the set of methods it supplies.
            for index, decl in enumerate(own):
                decl.source_file = PrebuiltStdlibSource(decl.source_file)
                if index == 0:
                    decl.source_file.mentions = mentions
                CompilerStdlibSource.stamp_nested(decl)

    def verify(self, analyzed: AnalyzedProgram, prepared: Mapping[str, ModularPreparedInterface]) -> bool:
        """Verify fresh dependency facts before any speculative result can enter the unit store."""
        actual = dict(self.records)
        stale: set[str] = set()
        for group in self.scan.topo_order:
            if group not in self.records:
                continue
            if not stale.isdisjoint(self.scan.reached[group]):
                stale.add(group)
                continue
            for dep in self.scan.reached[group]:
                if dep in actual:
                    continue
                if dep not in prepared:
                    return False
                summary = ModularPreparedSummary.prepare(self._by_group.get(dep, ()), analyzed)
                self.verified_summaries[dep] = summary
                actual[dep] = ModularGroupRecord(
                    interface_content_hash=prepared[dep].interface_content_hash,
                    btrs_digest=summary.digest,
                    native_digest=self.scan.native_digests.get(dep, ""),
                )
            key = ModularCompiler.group_analysis_key(self._context, group, self.scan, actual, False, "")
            if not key or key != self._analysis_keys[group]:
                stale.add(group)
        if not stale:
            return True
        # Only carry identities across attempts. The next analyzer needs
        # fresh ASTs and must check the receipts again against its own facts.
        self.retry_groups = frozenset(self.interfaces) | (frozenset(self.records) - stale)
        return False

    def index_packages(self, source: ResolvedSource, context: str) -> None:
        """Cache exported modules and their private imports across entry points."""
        if not source.exported_package_files:
            return
        scan = self.scan
        root = scan.groups.group_of(source.root_source_path)
        for group in scan.topo_order:
            if group == root or group in self.stdlib:
                continue
            if not any(path in source.exported_package_files for path in scan.files_by_group[group]):
                continue
            for dep in scan.reached[group]:
                if dep == root or dep in self.stdlib or dep in scan.native_digests or dep in self.package_keys:
                    continue
                self.package_keys[dep] = ProgramInterface.cache_key(
                    self.PACKAGE_KIND + ":" + context, dep, scan.source_digests[dep] + scan.import_edge_digests[dep]
                )

    def _interface_key(self, group: str) -> str:
        # A complete, pre-analysis interface is syntax only. The importing
        # program still runs visibility, specialization, analysis and lowering.
        if group in self.package_keys:
            return self.package_keys[group]
        return ProgramInterface.cache_key(
            self.INTERFACE_KIND + ":" + self._context, group, self.scan.source_digests[group]
        )

    def _load_interface(self, group: str) -> bool:
        store, input_path = self._store, self._input_path
        if store is None:
            return False
        kind = self.PACKAGE_KIND if group in self.package_keys else self.INTERFACE_KIND
        digest = ProgramInterface.cached_input(store, self._interface_key(group), kind, input_path)
        if not digest:
            return False
        data = ProgramInterface.load_binary(
            store,
            ModularGroupRecord.BTRI_KIND,
            "group:" + group,
            digest,
            ProgramInterface.MAX_SNAPSHOT_BYTES,
            input_path,
        )
        markers: dict[int, str] = {}
        decls = InterfaceIndex(data, line_map=self.scan.line_numbers.merged(group)).decode_all(markers)
        if markers or not self._complete(decls, full_bodies=True):
            return False
        self.interfaces[group] = decls
        if group in self.package_keys:
            self.package_hits += 1
        return True

    def prepare(
        self,
        store: ModuleUnitStore,
        context: str,
        input_path: str | None,
        reuse: bool,
        retry_groups: frozenset[str] = frozenset(),
    ) -> None:
        """Compute publication keys even on a source retry that replaces a stale record."""
        self._context = context
        self._store, self._input_path = store, input_path
        scan = self.scan
        for group in scan.topo_order:
            # Bind the entire conditioned source graph before opening a body
            # receipt. Semantic facts are checked separately after analysis.
            if not self._require_reachability and group in self.stdlib:
                deps = sorted(scan.outgoing[group] - {group})
                if all(dep in self._inputs for dep in deps):
                    self._inputs[group] = ProgramInterface.cache_key(
                        self.KIND + ":" + context,
                        group,
                        scan.source_digests[group]
                        + scan.import_edge_digests[group]
                        + scan.native_digests.get(group, "")
                        + "".join(self._inputs[dep] for dep in deps),
                    )
            if group not in self.candidates or (not reuse and group not in retry_groups):
                continue
            receipt = self._inputs.get(group)
            if not receipt:
                continue
            payload = store.load_module_unit(receipt, input_path)
            if not payload or payload[0] != self.KIND or len(payload[1]) <= 128:
                continue
            text = payload[1][128:]
            if payload[1][:128] != ProgramInterface.input_receipt(receipt, ModularTextWriter.sha256_text(text)):
                continue
            reader = ModularTextReader(text)
            key = reader.read_str()
            # Match the canonical decimal spelling before it can control a loop.
            count = reader.read_str()
            shards = next((n for n in range(1, ModuleUnitCompiler.MAX_GROUP_SHARDS + 1) if str(n) == count), 0)
            if not shards:
                continue
            mentions = reader.read_strings()
            record = ModularGroupRecord.read_from(reader)
            if (
                record is None
                or not reader.at_end()
                or not key
                or record.group != group
                or record.source_digest != scan.source_digests[group]
                or record.has_pruned_bodies
                or record.needs_foreign_bodies
                or record.warnings
                or record.weak_targets
            ):
                continue
            markers: dict[int, str] = {}
            try:
                data = ProgramInterface.load_binary(
                    store,
                    ModularGroupRecord.BTRI_KIND,
                    "group:" + group,
                    record.btri_digest,
                    ProgramInterface.MAX_SNAPSHOT_BYTES,
                    input_path,
                )
                decls = InterfaceIndex(data, line_map=scan.line_numbers.merged(group)).decode_all(markers)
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
                if (
                    shards > len(markers)
                    or len(summaries) != len(markers)
                    or not self._owns_bodies(decls)
                    # select() checks imported classes against the resolved graph.
                    or not self._elidable(decls, set())
                ):
                    continue
            except ValueError, OSError, RecursionError, OverflowError:
                continue
            self.records[group] = record
            self.shards[group] = shards
            self._analysis_keys[group] = key
            self._mentions[group] = tuple(mentions)
            self._bodies[group] = (decls, markers, summaries)
        # Prefer a checked owner to its full syntax. Load the latter only
        # on a miss or if this application's effects need the real bodies.
        for group in scan.topo_order:
            if group in self.records or (not reuse and group not in retry_groups):
                continue
            if group in self.candidates or group in self.package_keys:
                self._try_interface(group)

    def _try_interface(self, group: str) -> bool:
        try:
            return self._load_interface(group)
        except ValueError, OSError, RecursionError, OverflowError:
            return False

    def restore(self, program: Program, source: ResolvedSource, filename: str) -> None:
        """Give effect checks real bodies only in the groups they can inspect."""
        for decls in self.interfaces.values():
            program.declarations.extend(decls)
        required: set[str] = set()
        if self.records:
            invocations = self.scan.invocation_owners(source)
            for decl in program.declarations:
                direct = ModularCompiler.declarations_need_foreign_bodies((decl,))
                if not direct and not (invocations and ModularCompiler.declarations_need_foreign_bodies((decl,), True)):
                    continue
                pos = source.map_line(decl.line, "combined")
                owner = self.scan.group_of_file.get(pos[0]) if pos else None
                if not owner or isinstance(decl, AnnotationDecl):
                    required.update(self.records)
                    break
                if direct or "" in invocations or not invocations.isdisjoint(self.scan.reached[owner]):
                    required.update(self.scan.reached[owner])
        for group, (decls, markers, summaries) in self._bodies.items():
            if group in required:
                if self._try_interface(group):
                    program.declarations.extend(self.interfaces[group])
                else:
                    parsed = ModularCompiler._parse_single_group(group, source, self.scan, filename)
                    program.declarations.extend(parsed.declarations)
                del self.records[group]
                del self.shards[group]
                continue
            program.declarations.extend(decls)
            self.elided.update(markers)
            for row in summaries:
                if row.blocking:
                    self.blocking[row.label] = row.blocking
                if row.realtime_category:
                    self.realtime[row.label] = (row.realtime_category, row.realtime_operation, tuple(row.realtime_path))
                if row.diverges:
                    self.diverges.add(row.label)
                if row.borrow_only:
                    self.borrow[row.label] = frozenset(row.borrow_only)
        program.declarations.sort(key=lambda declaration: declaration.line)

    def remaining_source(self) -> str | None:
        if not self.records and not self.interfaces:
            return None
        lines = self.scan.user_lines.copy()
        for group in self.records.keys() | self.interfaces.keys():
            for start, end in self.scan.line_spans_by_group[group]:
                lines[start:end] = [""] * (end - start)
        return "\n".join(lines)

    def publish(
        self,
        store: ModuleUnitStore,
        record: ModularGroupRecord,
        records: Mapping[str, ModularGroupRecord],
        input_path: str | None,
        shards: int,
    ) -> None:
        if self._context and record.group in self.pending_interfaces:
            receipt = self._interface_key(record.group)
            digest = ProgramInterface.store_binary(
                store,
                ModularGroupRecord.BTRI_KIND,
                "group:" + record.group,
                self.pending_interfaces[record.group],
                input_path,
            )
            kind = self.PACKAGE_KIND if record.group in self.package_keys else self.INTERFACE_KIND
            store.store_module_unit(receipt, kind, ProgramInterface.input_receipt(receipt, digest), input_path)
            return
        if record.group not in self.eligible or record.group in self.records or record.group not in self._inputs:
            return
        if record.has_pruned_bodies or record.needs_foreign_bodies or record.warnings or record.weak_targets:
            return
        if not 1 <= shards <= ModuleUnitCompiler.MAX_GROUP_SHARDS:
            return
        key = ModularCompiler.group_analysis_key(self._context, record.group, self.scan, records, False, "")
        if not key:
            return
        receipt = self._inputs[record.group]
        writer = ModularTextWriter()
        writer.write_str(key)
        writer.write_str(str(shards))
        writer.write_strings(self._mentions[record.group])
        record.write_to(writer)
        text = writer.finish()
        bound = ProgramInterface.input_receipt(receipt, ModularTextWriter.sha256_text(text))
        store.store_module_unit(receipt, self.KIND, bound + text, input_path)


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

    @staticmethod
    def context_digest(
        options: CompilerOptions,
        target: str,
        native_defines: Sequence[tuple[str, str]],
        dsp_only_roots: Sequence[tuple[str, str]],
        stdlib_archive_digest: str = "",
        *,
        require_reachability: bool = False,
    ) -> str:
        h = hashlib.sha256(b"btrc-modular-context-v2\n")
        base_ctx = ModuleUnitCompiler._cache_context(options, target, native_defines, stdlib_archive_digest)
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

    @staticmethod
    def declarations_need_foreign_bodies(declarations: Sequence[Any], include_realtime: bool = False) -> bool:
        for decl in declarations:
            if isinstance(decl, FunctionDecl):
                if (
                    decl.is_nothrow
                    or decl.is_noalloc
                    or decl.is_alloc_arena
                    or (include_realtime and (decl.is_realtime or decl.dsp_mode == "elementwise"))
                ):
                    return True
            elif isinstance(decl, ClassDecl):
                for m in decl.members:
                    if isinstance(m, MethodDecl) and (
                        m.is_nothrow
                        or m.is_noalloc
                        or m.is_alloc_arena
                        or (include_realtime and (m.is_realtime or m.dsp_mode == "elementwise"))
                    ):
                        return True
            elif isinstance(decl, AnnotationDecl):
                for tag in decl.forbids:
                    if tag != "blocking" and not tag.startswith("blocking:"):
                        return True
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
    ) -> dict[str, ModularPreparedInterface]:
        if source.stdlib_source:
            return {}
        scan = ModularGroupScan(source)
        if len(scan.topo_order) >= ProgramInterface.MAX_SNAPSHOT_GROUPS:
            return {}
        decls_by_group: dict[str, list[Any]] = {grp: [] for grp in scan.topo_order}
        for decl in source_declarations:
            pos = source.map_line(getattr(decl, "line", 0), "combined")
            if pos is None or pos[0] not in scan.group_of_file:
                continue
            grp = scan.group_of_file[pos[0]]
            if grp in decls_by_group:
                decls_by_group[grp].append(decl)
        return {grp: cls.prepare_group_interface(decls_by_group[grp], scan.line_numbers) for grp in scan.topo_order}

    @staticmethod
    def _scalar_record(decl: StructDecl) -> bool:
        """A record without implicit calls, foreign type dependencies or GPU attributes."""
        if decl.is_forward or decl.is_union or decl.decorators or not decl.fields:
            return False
        for member in decl.fields:
            if not isinstance(member, ast.FieldDef) or member.value is not None or member.is_position or member.is_flat:
                return False
            field_type = member.type
            if (
                not TypeSystem.is_numeric_type(field_type)
                or TypeSystem.is_known_integer_typedef_name(field_type.base)
                or field_type.base.startswith("enum ")
                or field_type.is_nullable
                or field_type.generic_value is not None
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
        """Split only explicitly named callables. The ordered inventory guards unsuccessful lookups."""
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
        for index, decl in enumerate(declarations):
            if not isinstance(decl, (FunctionDecl, ClassDecl, StructDecl)) or not decl.name or decl.name in owners:
                return
            if decl.name != rec.symbol_names[index] or decl.name.startswith("__") or decl.name in ("main", "btrc_main"):
                return
            owners[decl.name] = index
            shape.write_str(decl.name)
            if isinstance(decl, StructDecl):
                if not ModularCompiler._scalar_record(decl):
                    return
                # Bind the complete ordered layout for every importer, including
                # callers that use the type only through another declaration.
                shape.write_str("struct")
                shape.write_str(prepared.declaration_hashes[index])
                continue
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
                shape.write_str("class")
            else:
                members = [decl]
                shape.write_str("function")
            shape.write_int(len(members))
            for member in members:
                if isinstance(decl, ClassDecl) and (
                    not isinstance(member, MethodDecl)
                    or member.access != "class"
                    or member.is_constructor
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
                shape.write_str(label)
        # Attach all effects and ownership facts to the same declaration as its signature.
        if not labels or len(labels) != len(summary.rows):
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

    @staticmethod
    def _record_uses(
        rec: ModularGroupRecord,
        declarations: Sequence[Any],
        header: str,
        scan: ModularGroupScan,
        records: Mapping[str, ModularGroupRecord],
    ) -> None:
        """Keep named reads and references which callers can inherit through defaults, types or templates."""
        candidates: set[str] = set()
        for dep in scan.reached[rec.group]:
            if dep != rec.group and (source := records.get(dep)) is not None and source.entry_shape:
                candidates.update(source.symbol_names)
        # Redeclaring a visible name reads its overload family even without a call.
        names = candidates.intersection(rec.symbol_names)
        if rec.entry_shape and len(rec.symbol_names) > 1:
            candidates.update(rec.symbol_names)
        if not candidates:
            return
        StdlibReachability.mentioned_names(list(declarations), names)
        used = sorted(candidates if rec.preproc_texts else candidates & names)
        rec.used_entries = used
        rec.exposed_entries = [
            name
            for name in used
            if rec.preproc_texts or rec.header_hash != rec.interface_content_hash or f'"{name}"' in header
        ]

    @classmethod
    def build_group_record(
        cls,
        group: str,
        source_digest: str,
        native_digest: str,
        declarations: Sequence[Any],
        analyzed: AnalyzedProgram,
        source: ResolvedSource,
        line_numbers: GroupLineNumbers,
        prepared: ModularPreparedInterface | None = None,
        summary: ModularPreparedSummary | None = None,
    ) -> tuple[ModularGroupRecord, str, bytes, bytes]:
        rec = ModularGroupRecord(group=group, source_digest=source_digest, native_digest=native_digest)
        if prepared is None:
            prepared = cls.prepare_group_interface(declarations, line_numbers)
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
            pos = source.map_line(getattr(decl, "line", 0), "combined")
            file_path = pos[0] if pos is not None else ""
            fid = SourceDependencyGraph.canonical_file(file_path) if file_path else ""
            if fid:
                group_file_ids.add(fid)
            if isinstance(decl, FunctionDecl):
                if decl.is_realtime or decl.dsp_mode == "elementwise":
                    rec.has_realtime_safe = True
                if decl.name in ("main", "btrc_main"):
                    rec.has_main_entry = True
                exp_sym = ExportAnalyzer.symbol(decl)
                if exp_sym:
                    exp_seen.add(exp_sym)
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
            pos = source.map_line(line, "combined")
            if pos is not None and SourceDependencyGraph.canonical_file(pos[0]) in group_file_ids:
                local_weak_targets.add(base)
        rec.weak_targets = sorted(local_weak_targets)
        rec.exports = sorted(exp_seen)
        user_lines = source.user_source.split("\n") if source.user_source else []
        stdlib_lines = source.stdlib_source.count("\n") + 1 if source.stdlib_source else 0
        for diag in analyzed.diags:
            if diag.severity != "warning":
                continue
            pos = source.map_line(diag.line, "combined")
            if pos is None:
                continue
            fid = SourceDependencyGraph.canonical_file(pos[0])
            if fid not in group_file_ids:
                continue
            u_idx = diag.line - stdlib_lines - 1
            text_line = user_lines[u_idx] if 0 <= u_idx < len(user_lines) else ""
            rec.warnings.append(ModularCachedWarning(diag.message, pos[0], pos[1], diag.col, text_line, True))
        if not any(isinstance(getattr(d, "source_file", None), CompilerStdlibSource) for d in declarations):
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
    ) -> str:
        h = hashlib.sha256(b"btrc-group-analysis-input-v2\n")
        ModuleUnitCompiler._append_key_field(h, mod_context)
        ModuleUnitCompiler._append_key_field(h, group)
        ModuleUnitCompiler._append_key_field(h, scan.source_digests[group])
        ModuleUnitCompiler._append_key_field(h, scan.native_digests.get(group, ""))
        ModuleUnitCompiler._append_key_field(h, scan.import_edge_digests.get(group, ""))
        ModuleUnitCompiler._append_key_field(h, stdlib_digest)
        ModuleUnitCompiler._append_key_field(h, "1" if needs_foreign_bodies else "0")
        deps = sorted(scan.reached[group])
        consumer = consumer or records.get(group)
        used = set(consumer.used_entries) if consumer is not None else set()
        for dep in deps:
            if dep != group and dep in records:
                used.update(records[dep].exposed_entries)
        ModuleUnitCompiler._append_key_field(h, str(len(deps)))
        for dep in deps:
            if dep == group:
                continue
            dep_rec = records.get(dep)
            if dep_rec is None:
                return ""
            ModuleUnitCompiler._append_key_field(h, dep)
            if dep_rec.entry_shape and consumer is not None and not needs_foreign_bodies:
                ModuleUnitCompiler._append_key_field(h, dep_rec.entry_shape)
                for name, digest in zip(dep_rec.symbol_names, dep_rec.entry_hashes):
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
    ) -> None:
        snap = build.generation_snapshot
        if snap is None or source.stdlib_source or options.stdlib_archive is not None:
            return
        if native_plan.generated_units and options.package_archives:
            return
        scan = prebuilt.scan if prebuilt is not None else ModularGroupScan(source)
        if len(scan.topo_order) >= ProgramInterface.MAX_SNAPSHOT_GROUPS:
            return
        decls_by_group: dict[str, list[Any]] = {grp: [] for grp in scan.topo_order}
        for decl in source_declarations:
            pos = source.map_line(getattr(decl, "line", 0), "combined")
            if pos is None or pos[0] not in scan.group_of_file:
                continue
            grp = scan.group_of_file[pos[0]]
            if grp in decls_by_group:
                decls_by_group[grp].append(decl)

        groups_with_native_invoc = scan.invocation_owners(source)

        prev_gen = self._load_latest_generation(store, context, source.root_source_path, input_path)
        prior_rows = {row.group: row for row in prev_gen.group_rows} if prev_gen is not None else {}

        built_records: dict[str, ModularGroupRecord] = {}
        built_btris: dict[str, bytes] = {}
        built_btrss: dict[str, bytes] = {}
        for grp in scan.topo_order:
            if prebuilt is not None and grp in prebuilt.records:
                built_records[grp] = prebuilt.records[grp]
                continue
            rec, _hdr, btri, btrs = self.build_group_record(
                grp,
                scan.source_digests[grp],
                scan.native_digests.get(grp, ""),
                decls_by_group[grp],
                analyzed,
                source,
                scan.line_numbers,
                prepared=prepared_interfaces.get(grp) if prepared_interfaces is not None else None,
                summary=prebuilt.verified_summaries.get(grp) if prebuilt is not None else None,
            )
            if not rec.needs_foreign_bodies and rec.has_realtime_safe:
                if "" in groups_with_native_invoc or any(dep in groups_with_native_invoc for dep in scan.reached[grp]):
                    rec.needs_foreign_bodies = True
            self._record_uses(rec, decls_by_group[grp], _hdr, scan, built_records)
            built_records[grp] = rec
            built_btris[grp] = btri
            built_btrss[grp] = btrs

        analysis_keys: dict[str, str] = {}
        for grp in scan.topo_order:
            rec = built_records[grp]
            prow = prior_rows.get(grp)
            if grp in built_btris and (prow is None or prow.btri_digest != rec.btri_digest):
                ProgramInterface.store_binary(
                    store, ModularGroupRecord.BTRI_KIND, "group:" + grp, built_btris[grp], input_path
                )
            if grp in built_btrss and (prow is None or prow.btrs_digest != rec.btrs_digest):
                ProgramInterface.store_binary(
                    store, ModularGroupRecord.BTRS_KIND, "group:" + grp, built_btrss[grp], input_path
                )
            akey = self.group_analysis_key(
                context, grp, scan, built_records, rec.needs_foreign_bodies, scan.stdlib_source_digest
            )
            if akey:
                if prow is None or prow.analysis_key != akey:
                    store.store_module_unit(akey, ModularGroupRecord.RECORD_KIND, rec.to_text(), input_path)
                analysis_keys[grp] = akey
                if prebuilt is not None and not source.qualified_names:
                    prebuilt.publish(store, rec, built_records, input_path, snap.group_shards.get(grp, 0))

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
        gen.type_argument_groups = list(snap.type_argument_groups)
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

        scan = ModularGroupScan(source)
        if not scan.topo_order or len(scan.topo_order) >= ProgramInterface.MAX_SNAPSHOT_GROUPS:
            return miss

        prior_group_rows: dict[str, ModularGenGroupRow] = {}
        prior_group_records: dict[str, ModularGroupRecord] = {}
        if prior_gen is not None:
            for row in prior_gen.group_rows:
                prior_group_rows[row.group] = row
            changed_sources = 0
            for grp in scan.topo_order:
                prow = prior_group_rows.get(grp)
                if prow is None:
                    changed_sources += 1
                    continue
                if prow.source_digest != scan.source_digests[grp] or prow.native_digest != scan.native_digests.get(
                    grp, ""
                ):
                    changed_sources += 1
            if not force_always and (
                (changed_sources > 0 and len(scan.topo_order) < 2)
                or (changed_sources >= len(scan.topo_order))
                or (changed_sources > 2 and changed_sources * 4 > len(scan.topo_order))
            ):
                return miss
            if len(prior_gen.group_records) != len(prior_gen.group_rows):
                return miss

        records: dict[str, ModularGroupRecord] = {}
        analyzed_groups: dict[str, ModularAnalyzedGroup] = {}
        reverted_groups: dict[str, str] = {}
        sig_changed_groups: set[str] = set()
        projected_changes: dict[str, set[str]] = {}
        btri_cache: dict[str, bytes] = {}
        btrs_cache: dict[str, tuple[CallableSummary, ...]] = {}
        analyzed_count = 0
        reused_count = 0
        early_cutoff_count = 0

        all_extra_preproc: list[tuple[str, str]] = []
        qual_owner_by_name: dict[str, str] = {}
        has_qual_collision = False
        if prior_gen is not None:
            for prec in prior_gen.group_records:
                prior_group_records[prec.group] = prec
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
        stdlib_symbols = self.frontend.stdlib.symbol_files()

        start_analyze = time.perf_counter() if profile is not None else 0.0
        # Defer the entire reverse closure of each changed interface. Every
        # outside dependency then has a current record, even for sibling importers.
        work = list(scan.topo_order)
        cursor = 0
        while cursor < len(work):
            deferred = cursor >= len(scan.topo_order)
            grp = work[cursor]
            cursor += 1
            if not deferred and not sig_changed_groups.isdisjoint(scan.reached[grp]):
                work.append(grp)
                continue

            prev_rec = prior_group_records.get(grp)
            prev_needs_foreign = prev_rec.needs_foreign_bodies if prev_rec is not None else False
            # A stable inventory permits a precise lookup once its dependencies
            # have current records. Structural changes retain the broad batch.
            broad_change = deferred and any(
                dep not in projected_changes for dep in sig_changed_groups & scan.reached[grp]
            )
            akey = (
                ""
                if broad_change
                else self.group_analysis_key(
                    context, grp, scan, records, prev_needs_foreign, scan.stdlib_source_digest, prev_rec
                )
            )
            dep_source_changed = False
            if grp in prior_group_rows:
                for dep in scan.reached[grp]:
                    if dep == grp:
                        continue
                    drow = prior_group_rows.get(dep)
                    if drow is None or drow.source_digest != scan.source_digests[dep]:
                        dep_source_changed = True
                        break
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
                        or prow.shards != 1
                        or cached_rec.interface_content_hash != prow.interface_content_hash
                        or cached_rec.header_hash != prow.header_hash
                    ):
                        can_reuse_cached = False
                if can_reuse_cached:
                    records[grp] = cached_rec
                    reused_count += 1
                    if dep_source_changed:
                        early_cutoff_count += 1
                    if hit_from_store and prior_gen is not None:
                        reverted_groups[grp] = akey
                    continue

            # A single changed provider permits a shared semantic analysis.
            # Keep independent edits and groups requiring foreign bodies separate.
            batch = [grp]
            if deferred and len(sig_changed_groups) == 1 and prev_rec is not None and not prev_needs_foreign:
                changed_entries = projected_changes.get(next(iter(sig_changed_groups)))
                while cursor < len(work):
                    candidate = prior_group_records.get(work[cursor])
                    if candidate is None or candidate.needs_foreign_bodies:
                        break
                    # Only batch known misses. A downstream group may cut off
                    # once its real caller has published a fresh summary.
                    if changed_entries is not None and changed_entries.isdisjoint(candidate.used_entries):
                        break
                    batch.append(work[cursor])
                    cursor += 1
            reached = {dep for member in batch for dep in scan.reached[member]}
            active_files = frozenset(fid for member in batch for fid in scan.files_by_group[member])
            try:
                owned = {
                    member: list(self._parse_single_group(member, source, scan, filename).declarations)
                    for member in batch
                }
            except (LexerError, ParseError, RecursionError) as err:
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
            if source.native_declarations:
                for decl in source.native_declarations:
                    origin = getattr(decl, "source_file", None)
                    owner = (
                        scan.groups.group_of(SourceDependencyGraph.canonical_file(str(origin)))
                        if isinstance(origin, (NativeHeaderSource, NativeGeneratedSource)) and str(origin)
                        else ""
                    )
                    if not owner or owner in reached:
                        if isinstance(origin, (NativeHeaderSource, NativeGeneratedSource)):
                            origin.stdlib_owned = self.frontend._compiler_resolved_stdlib_import(source, str(origin))
                        closure_natives.append(decl)
                        if isinstance(origin, NativeHeaderSource) and origin.coalesced:
                            coalesced_names.add(decl.alias if isinstance(decl, TypedefDecl) else decl.name)
                        if (
                            own_has_realtime
                            and isinstance(origin, NativeHeaderSource)
                            and getattr(origin, "invocation", "")
                        ):
                            needs_foreign = True

            if needs_foreign and len(batch) > 1:
                return miss
            # Forcing group analysis cannot make a previously elided body valid.
            if unreached_stdlib_set:
                mentioned: set[str] = set()
                for d in own_decls:
                    StdlibReachability.mentioned_names(d, mentioned)
                if mentioned & unreached_stdlib_set:
                    return miss

            elided_bodies: dict[int, str] = {}
            ext_blocking: dict[str, str] = {}
            ext_realtime: dict[str, tuple[str, str, tuple[str, ...]]] = {}
            ext_diverges: set[str] = set()
            ext_borrow_only: dict[str, frozenset[int]] = {}
            combined_source_decls: list[Any] = []

            for dep in sorted(reached):
                if dep in owned:
                    continue
                dep_rec = records.get(dep)
                if dep_rec is None:
                    return miss
                if needs_foreign:
                    try:
                        dep_parsed = self._parse_single_group(dep, source, scan, filename)
                    except LexerError, ParseError, RecursionError:
                        return miss
                    combined_source_decls.extend(dep_parsed.declarations)
                    continue
                btri_bytes = btri_cache.get(dep)
                if btri_bytes is None:
                    try:
                        btri_bytes = ProgramInterface.load_binary(
                            store,
                            ModularGroupRecord.BTRI_KIND,
                            "group:" + dep,
                            dep_rec.btri_digest,
                            ProgramInterface.MAX_SNAPSHOT_BYTES,
                            input_path,
                        )
                    except ValueError, OSError:
                        return miss
                    btri_cache[dep] = btri_bytes
                try:
                    idx = InterfaceIndex(btri_bytes, line_map=scan.line_numbers.merged(dep))
                    combined_source_decls.extend(idx.decode_all(elided_bodies))
                except ValueError, OSError:
                    return miss
                sum_rows = btrs_cache.get(dep)
                if sum_rows is None:
                    try:
                        btrs_data = ProgramInterface.load_binary(
                            store,
                            ModularGroupRecord.BTRS_KIND,
                            "group:" + dep,
                            dep_rec.btrs_digest,
                            ProgramInterface.MAX_SNAPSHOT_BYTES,
                            input_path,
                        )
                        sum_rows = SummaryFile.read(btrs_data)
                    except ValueError, OSError:
                        return miss
                    btrs_cache[dep] = sum_rows
                for srow in sum_rows:
                    if srow.blocking:
                        ext_blocking[srow.label] = srow.blocking
                    if srow.realtime_category:
                        ext_realtime[srow.label] = (
                            srow.realtime_category,
                            srow.realtime_operation,
                            tuple(srow.realtime_path),
                        )
                    if srow.diverges:
                        ext_diverges.add(srow.label)
                    if srow.borrow_only:
                        ext_borrow_only[srow.label] = frozenset(srow.borrow_only)

            combined_source_decls.extend(own_decls)
            combined_source_decls.sort(key=lambda d: getattr(d, "line", 0))
            self.frontend._stamp_declaration_files(combined_source_decls, source, "combined")

            sub_program = Program(declarations=list(closure_natives) + combined_source_decls)

            try:
                self.frontend.verify_tests(
                    sub_program,
                    source,
                    extra_directives=all_extra_preproc,
                    active_files=active_files,
                )
                ext_syms: dict[str, set[str]] = {k: set(v) for k, v in stdlib_symbols.items()}
                ext_typs: dict[str, set[str]] = {}
                if prior_gen is not None:
                    for other_grp in prior_group_records:
                        if other_grp in reached:
                            continue
                        orec = records.get(other_grp, prior_group_records[other_grp])
                        for sn, sf in zip(orec.symbol_names, orec.symbol_files):
                            ext_syms.setdefault(sn, set()).add(sf)
                        for tn, tf in zip(orec.type_names, orec.type_files):
                            ext_typs.setdefault(tn, set()).add(tf)
                visibility = ImportVisibilityChecker(
                    sub_program,
                    source.provenance,
                    source.graph,
                    external_symbol_files=ext_syms,
                    external_type_files=ext_typs,
                    disabled_prelude_files=self.frontend.stdlib.prelude_files() if source.prelude_disabled else (),
                )
                qualified = PackageQualifiedTypes(visibility)
                errors = visibility.check(active_files=active_files) or qualified.apply()
                if errors:
                    raise FrontendVisibilityError(errors)
                if qualified.summary and not force_always:
                    return miss
            except (FrontendVisibilityError, PreprocessorConditionalError, RecursionError) as err:
                return ModularCompileAttempt(
                    True,
                    self._result(source, options, profile, failure=self._failure_for(err)),
                    analyzed_count,
                    reused_count,
                    early_cutoff_count,
                )

            # Visibility uses the actual imports. Semantics needs their canonical
            # declarations even when a sibling owns the combined native adapter.
            if coalesced_names:
                visible = {id(decl) for decl in closure_natives}
                selected = []
                for decl in source.native_declarations:
                    origin = getattr(decl, "source_file", None)
                    if isinstance(origin, NativeHeaderSource):
                        if origin.coalesced:
                            continue
                        name = decl.alias if isinstance(decl, TypedefDecl) else decl.name
                        if id(decl) not in visible:
                            if name not in coalesced_names:
                                continue
                            origin.stdlib_owned = self.frontend._compiler_resolved_stdlib_import(source, str(origin))
                    elif id(decl) not in visible:
                        continue
                    selected.append(decl)
                sub_program.declarations = selected + combined_source_decls
            own_is_stdlib = any(isinstance(getattr(d, "source_file", None), CompilerStdlibSource) for d in own_decls)
            prepared_own = {
                member: self.prepare_group_interface(declarations, scan.line_numbers)
                for member, declarations in owned.items()
            }
            try:
                analyzed = self._analyze(
                    sub_program,
                    None,
                    source.native_plan.target,
                    prune_stdlib=options.dce and not options.stdlib_strict and not own_is_stdlib,
                    report_ui_escapes=options.report_ui_escapes,
                    warn_unmarked_blocking=options.warn_unmarked_blocking,
                    error_unmarked_blocking=options.error_unmarked_blocking,
                    exported_package_files=source.exported_package_files,
                    dsp_only_roots=source.dsp_only_roots,
                    external_blocking_effects=ext_blocking,
                    warn_nullable=options.warn_nullable,
                    summarize=True,
                    elided_bodies=elided_bodies,
                    external_realtime_witnesses=ext_realtime,
                    external_diverges=ext_diverges,
                    external_borrow_only=ext_borrow_only,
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
                if own_is_stdlib and options.dce and not options.stdlib_strict:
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

            # Finish in topological order so each key sees the fresh summaries
            # of its own dependencies and never depends on an unrelated sibling.
            for member, declarations in owned.items():
                fresh_rec, hdr, btri, btrs = self.build_group_record(
                    member,
                    scan.source_digests[member],
                    scan.native_digests.get(member, ""),
                    declarations,
                    analyzed,
                    source,
                    scan.line_numbers,
                    prepared=prepared_own[member],
                )
                fresh_rec.needs_foreign_bodies = needs_foreign
                self._record_uses(fresh_rec, declarations, hdr, scan, records)
                ProgramInterface.store_binary(store, ModularGroupRecord.BTRI_KIND, "group:" + member, btri, input_path)
                ProgramInterface.store_binary(store, ModularGroupRecord.BTRS_KIND, "group:" + member, btrs, input_path)
                fresh_key = self.group_analysis_key(
                    context, member, scan, records, fresh_rec.needs_foreign_bodies, scan.stdlib_source_digest, fresh_rec
                )
                if fresh_key:
                    store.store_module_unit(fresh_key, ModularGroupRecord.RECORD_KIND, fresh_rec.to_text(), input_path)
                records[member] = fresh_rec
                btri_cache[member] = btri
                btrs_cache[member] = SummaryFile.read(btrs)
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
                        if (
                            prow.interface_content_hash != fresh_rec.interface_content_hash
                            or prow.header_hash != fresh_rec.header_hash
                        ):
                            sig_changed_groups.add(member)
                            before = prior_group_records.get(member)
                            if (
                                before is not None
                                and fresh_rec.entry_shape
                                and before.entry_shape == fresh_rec.entry_shape
                            ):
                                changed_entries = {
                                    name
                                    for name, old, new in zip(
                                        fresh_rec.symbol_names, before.entry_hashes, fresh_rec.entry_hashes
                                    )
                                    if old != new
                                }
                                # A family spread across owners can change overload resolution
                                # outside this provider's own subprogram.
                                if any(
                                    other.group != member and not changed_entries.isdisjoint(other.symbol_names)
                                    for other in prior_gen.group_records
                                ):
                                    return miss
                                projected_changes[member] = changed_entries

        if profile is not None:
            counts = (
                f"modular-analysis=analyzed:{analyzed_count},reused:{reused_count},early-cutoff:{early_cutoff_count}"
            )
            analysis_mark = f"m2-analyze({counts})"
            profile[analysis_mark] = time.perf_counter() - start_analyze
        if prior_gen is None:
            return miss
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
        )
        if scoped is not None:
            return ModularCompileAttempt(True, scoped, analyzed_count, reused_count, early_cutoff_count)
        if profile is not None and not force_always:
            profile.pop(analysis_mark)
        return miss

    @staticmethod
    def _scoped_group_shards(own_decls: Sequence[Any]) -> int:
        """Return the exact non-generic shard count for `own_decls`, or -1 if it declares generic templates."""
        count = 0
        weight = 0
        for decl in own_decls:
            if isinstance(getattr(decl, "source_file", None), NativeHeaderSource):
                continue
            if isinstance(decl, ClassDecl) and decl.generic_params:
                return -1
            if isinstance(decl, FunctionDecl) and getattr(decl, "generic_params", None):
                return -1
            if isinstance(decl, FunctionDecl) and decl.body is not None and decl.gpu is None:
                count += 1
                weight += ClassLowerer.method_shard_weight(decl.body)
            elif isinstance(decl, ClassDecl) and not decl.is_aspect:
                for mem in decl.members:
                    if isinstance(mem, MethodDecl) and mem.generic_params:
                        return -1
                    if (
                        isinstance(mem, MethodDecl)
                        and not mem.is_constructor
                        and mem.name != "__del__"
                        and not mem.is_abstract
                        and mem.body is not None
                        and mem.gpu is None
                    ):
                        count += 1
                        weight += ClassLowerer.method_shard_weight(mem.body)
        if count >= 120:
            return max(2, min(ModuleUnitCompiler.MAX_GROUP_SHARDS, count // 45))
        if count >= 8 and weight >= 1200:
            return min(count, max(2, min(6, weight // 650)))
        return 1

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
            if su.has_raise != su.old_row.has_raise or su.new_clauses_digest != su.old_row.clauses_digest
        }
        prior_atoms = frozenset(prior_gen.program_error_atoms)
        if not changed_groups:
            return ErrorEffectSolution(prior_atoms), list(prior_gen.program_error_atoms)

        changed_units = [su for su in staged_units if su.base_group in changed_groups]
        prior_had_e = "E" in prior_atoms
        any_new_raise = any(su.has_raise for su in changed_units)
        if any_new_raise and not prior_had_e:
            return None
        if prior_had_e and any(su.old_row.has_raise and not su.has_raise for su in changed_units):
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
            for fn in su.unit.function_defs:
                sym = f"{su.error_group}/{fn.name}" if fn.is_static else fn.name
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
            for clause in su.err_clauses:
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
            if self._scoped_group_shards(ag.own_declarations) != shards:
                return None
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

        # A changed argument can invalidate a specialization in another group.
        # Let the instance store compare individual type digests in that case.
        if not sig_changed_groups.isdisjoint(prior_gen.type_argument_groups):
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
            if len(rows_by_base.get(grp, ())) != 1 or prior_group_rows[grp].shards != 1:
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
        prior_solution = ErrorEffectSolution(frozenset(prior_gen.program_error_atoms))
        for grp in current_order:
            if grp not in analyzed_groups and grp not in reverted_groups:
                continue
            shards = prior_group_rows[grp].shards
            dependencies = frozenset(scan.reached[grp])
            if grp in analyzed_groups:
                ag = analyzed_groups[grp]
                ag.analyzed.weak_target_bases = ag.analyzed.weak_target_bases | prior_weak_set
                interface = ProgramInterface.scoped_interface(
                    dependencies,
                    interfaces,
                    prior_gen.native_digests,
                    prior_gen.unowned_natives_digest,
                    prior_gen.others_digest,
                )
                shard_digests[grp] = ModuleUnitCompiler.non_generic_shard_digest(
                    grp,
                    dependencies,
                    prior_gen.shard_flags,
                    prior_gen.reach_rows,
                    cycles,
                    prior_gen.native_rows,
                    ModuleUnitCompiler.weak_detach_rows(ag.analyzed, ag.own_declarations),
                )
                scope_ids[grp] = ModuleUnitCompiler.scoped_program_identity(interface, shard_digests[grp])
            else:
                scope_ids[grp] = unit_by_group[grp].scoped_program_identity
                shard_digests[grp] = unit_by_group[grp].shard_program_digest

            # Shard zero owns the header used by all its siblings. Only skip
            # lowering once every shard and all its extra inputs have matched.
            candidates: dict[str, ModuleUnitRecord] = {}
            for shard in range(shards):
                state = grp if shard == 0 else f"{grp}#shard:{shard}"
                key_group = f"{grp}#shard:{shard}/{shards}" if shards > 1 else grp
                unit_keys[state] = ModuleUnitCompiler._cache_key(
                    unit_context, key_group, scan.source_digests[grp], scope_ids[grp]
                )
                if len(candidates) != shard:
                    continue
                old_row = unit_by_state[state]
                payload = store.load_module_artifacts(unit_keys[state], input_path)
                if payload is None:
                    continue
                candidate = ModuleUnitRecord.from_text(payload.record, payload.text, state)
                if candidate is None or candidate.kept_instances:
                    continue
                entries = {name for name in candidate.exports if name.startswith("__btrc_entry_")}
                if (
                    entries != set(prior_gen.program_owned_entries.get(old_row.unit_name, ()))
                    or (grp in analyzed_groups and payload.interface_header != analyzed_groups[grp].header)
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
                    text_digest=ModularTextWriter.sha256_text(rev_rec.text),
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

        # Phase 1: lower every shard of every analyzed group and extract group headers on shard 0.
        staged_units: list[_ModularStagedUnit] = []
        prior_prog_syms = frozenset(prior_gen.program_header_symbols)
        prior_prog_structs = frozenset(prior_gen.program_header_structs)
        has_prog_hdr = bool(prior_gen.program_header_key)
        reached_frozen = {k: frozenset(v) for k, v in scan.reached.items()}
        shared: dict[int, tuple[ProgramLoweringFacts, ModularHeaderIndex]] = {}

        for grp, ag in analyzed_groups.items():
            if grp in cache_hits and grp not in sig_changed_groups:
                continue
            shards = prior_group_rows[grp].shards
            program_id = id(ag.sub_program)
            if program_id in shared:
                facts, header_index = shared[program_id]
            else:
                ag.analyzed.external_lexical_type_names.update(next_lexical_set)
                facts = ProgramLoweringFacts()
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
            group_own_hdr = ""
            dep_hdrs: tuple[str, ...] = ()

            for shard in range(shards):
                state_name = grp if shard == 0 else f"{grp}#shard:{shard}"
                old_row = unit_by_state[state_name]
                unit_facts = ModuleLoweringFacts()
                unit_lowerer = self._lowerer(
                    ag.analyzed,
                    filename,
                    options,
                    source_map,
                    groups=scan.groups,
                    owned_group=grp,
                    program_facts=facts,
                    unit_facts=unit_facts,
                    declarations_elsewhere=True,
                    modular_headers=True,
                    shard_index=shard,
                    shard_count=shards,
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
                header_index.prepare_prologue(unit, grp)

                if shard == 0:
                    header_mod, header_provided, header_exported, is_empty = header_index.extract_header_ir(unit, grp)
                    header_pure = header_index.header_is_pure(header_mod, is_empty, grp)
                    own_hdr = ModularHeaderIndex.group_header_name(grp) if not is_empty else ""
                    old_had_hdr = bool(old_row.headers)
                    if bool(own_hdr) != old_had_hdr:
                        return None
                    group_own_hdr = own_hdr
                    dep_hdrs = header_index.resolve_dep_headers(grp, empty_groups)
                else:
                    if old_row.headers:
                        return None
                    header_mod = None
                    header_provided = None
                    header_exported = frozenset()
                    header_pure = False
                    own_hdr = ""

                assert header_index is not None
                for decl in ag.analyzed.program.declarations:
                    origin = getattr(decl, "source_file", None)
                    contract = origin.call_contract if isinstance(origin, NativeHeaderSource) else None
                    if contract is not None and contract.realtime_safe:
                        unit.realtime_safe_externals.add(decl.name)
                        if contract.adapter_symbol(decl.name) != decl.name:
                            unit.realtime_safe_externals.add("__builtin_trap")

                error_group = ModuleUnitCompiler.unit_name(state_name)
                err_analysis = ErrorEffectAnalysis(unit, self.runtime_catalog, HOSTED_ABI)
                err_clauses, has_raise, err_mentions = err_analysis.unit_inputs(error_group)
                new_clauses_digest = ModuleUnitCompiler.clauses_digest(err_clauses)

                rt_roots = [fn.name for fn in unit.function_defs if fn.is_realtime]
                if rt_roots or old_row.realtime_digest != ModuleUnitCompiler.realtime_digest(rt_roots, {}):
                    return None

                graph = ModuleUnitGraph.from_unit(unit, unit_facts)
                new_inst_refs = ModuleUnitCompiler.external_instance_refs(graph, prior_kept_inst_set)
                for iref in new_inst_refs:
                    instance_ref_deltas[iref] = instance_ref_deltas.get(iref, 0) + 1
                for old_ref in old_row.instance_refs:
                    instance_ref_deltas[old_ref] = instance_ref_deltas.get(old_ref, 0) - 1

                staged_units.append(
                    _ModularStagedUnit(
                        state_name=state_name,
                        base_group=grp,
                        shard_index=shard,
                        shard_count=shards,
                        error_group=error_group,
                        old_row=old_row,
                        ag=ag,
                        unit=unit,
                        unit_facts=unit_facts,
                        header_index=header_index,
                        header_mod=header_mod,
                        header_provided=header_provided,
                        header_exported=header_exported,
                        header_pure=header_pure,
                        own_hdr=own_hdr,
                        group_own_hdr=group_own_hdr,
                        dep_hdrs=dep_hdrs,
                        err_analysis=err_analysis,
                        err_clauses=err_clauses,
                        has_raise=has_raise,
                        err_mentions=err_mentions,
                        new_clauses_digest=new_clauses_digest,
                        graph=graph,
                        new_inst_refs=new_inst_refs,
                    )
                )

        # Phase 1.5: incremental Horn-clause verification and update of global error effects.
        solved_effects = self._solve_incremental_effects(store, input_path, prior_gen, staged_units)
        if solved_effects is None:
            return None
        next_global_effects, next_program_error_atoms = solved_effects
        if any(next_global_effects.holds(atom) != value for atom, value in cached_reads.items()):
            return None

        # Phase 2: optimize, emit headers & C units, and persist records.
        for su in staged_units:
            grp = su.base_group
            old_row = su.old_row
            unit = su.unit
            unit_scope = su.err_analysis.unit_solution(su.error_group, next_global_effects.project(su.err_mentions))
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

            for h in helpers:
                helper_deltas[h] = helper_deltas.get(h, 0) + 1
            for old_h in old_row.helpers:
                helper_deltas[old_h] = helper_deltas.get(old_h, 0) - 1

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
            if releases_cyclable != old_row.releases_cyclable:
                releases_delta += 1 if releases_cyclable else -1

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
                pending_headers.append((hkey, header_text))
                rec_headers = ((su.own_hdr, hdigest, hkey, previous[3]),)
                updated_header_texts[su.own_hdr] = header_text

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

            unit_key = unit_keys[su.state_name]
            link_fragment = NativeLinkPlan.module_fragment(su.error_group, text, kept)
            urec = ModuleUnitRecord(
                group=su.state_name,
                text=text,
                kept=kept,
                exports=exports,
                has_raise=su.has_raise,
                effect_clauses=tuple(su.err_clauses),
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
            rec_text = urec.to_text()
            if rec_text:
                pending_units.append((unit_key, rec_text, text, su.ag.header, link_fragment))
            updated_unit_rows[su.state_name] = ModularGenUnitRow(
                state_name=su.state_name,
                base_group=grp,
                unit_name=su.error_group,
                unit_key=unit_key if rec_text else "",
                text_digest=text_digest,
                kept=kept,
                scoped_program_identity=scope_ids[grp],
                shard_program_digest=shard_digests[grp],
                has_raise=su.has_raise,
                clauses_digest=su.new_clauses_digest,
                releases_cyclable=releases_cyclable,
                defines_entry=defines_entry,
                realtime_digest=old_row.realtime_digest,
                instance_refs=tuple(su.new_inst_refs),
                helpers=helpers,
                module_roots=urec.declaration_roots,
                consulted_sources=tuple(sorted(consulted_groups)),
                headers=rec_headers,
                pkg_headers=pkg_headers,
                uses_program_header=uses_program_header,
            )
            updated_unit_texts[su.state_name] = text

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
                            (SourceDependencyGraph.canonical_file(sfile), sline),
                            scan.stdlib_line_count + idx + 1,
                        )
            for warn in grec.warnings:
                combined_line = pos_lookup.get((SourceDependencyGraph.canonical_file(warn.file), warn.line))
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
